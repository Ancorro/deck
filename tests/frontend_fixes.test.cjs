const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const root = path.join(__dirname, '..');
const read = (p) => fs.readFileSync(path.join(root, p), 'utf8');
const plain = (v) => JSON.parse(JSON.stringify(v));

test('12-code.js tracks cmShownKey separately so closing a Code tab clears it before switching tabs', () => {
  const code = read('deck/static/app/12-code.js');
  const head = code.slice(code.indexOf('let codeShown'), code.indexOf('let cmLib'));
  const stash = code.slice(code.indexOf('function stashShown()'), code.indexOf('function codeStatus('));
  const closeFn = code.slice(code.indexOf('function closeCodeTab('), code.indexOf('const armed = new Set()'));
  const tabA = { key: 'a', name: 'a.js', state: 'STATE_A', dirty: false };
  const tabB = { key: 'b', name: 'b.js', state: 'STATE_B', dirty: false };
  const ctx = {
    codeTabs: [tabA, tabB],
    cmView: { state: 'LIVE_EDITED_A', scrollDOM: { scrollTop: 99 } },
    $: () => ({ remove() {} }),
    confirmClose: () => true,
    renderCodeTabs: () => {},
    saveCode: () => {},
    showCodeTab: (k) => { stashShownInVm(k); },
  };
  function stashShownInVm() { ctx.stashShown(); }
  vm.createContext(ctx);
  vm.runInContext(`${head}\ncodeShown = "a"; cmShownKey = "a";\n${stash}\n${closeFn}\nthis.stashShown = stashShown; this.closeCodeTab = closeCodeTab; this.getKeys = () => ({ codeShown, cmShownKey });`, ctx);
  ctx.closeCodeTab('a');
  assert.equal(tabB.state, 'STATE_B', 'closing tab A must not stash A editor state onto tab B');
  assert.equal(ctx.getKeys().codeShown, 'b');
  assert.equal(ctx.getKeys().cmShownKey, '');
});

test('index.html, style.css, and 01-core.js preserve critical HTML/CSS/toast fixes and retired removals', () => {
  const html = read('deck/static/index.html');
  const css = read('deck/static/style.css');
  const core = read('deck/static/app/01-core.js');
  assert.match(html, /<button type="button" id="harnessbtn"/);
  assert.match(html, /<button type="button" id="editcancel"/);
  assert.match(html, /<button type="submit" id="save"/);
  assert.match(html, /<button data-view="term"><span class="tl">Chat<\/span><\/button>/);
  assert.ok(!html.includes('id="msgshut"'), 'message box collapse toggle should be removed');
  assert.match(html, /id="boardfilters"/);
  for (const gone of ['tiptap', '12-editor.js', '/looks/', 'screensettings', 'id="links"', 'id="saves"', 'id="boardcork"']) {
    assert.ok(!html.includes(gone), `index.html should not reference removed ${gone}`);
  }
  assert.match(css, /#toasts \{[^}]*z-index: 70;[^}]*margin: 0; padding: 0; border: none; background: transparent;/);
  assert.match(css, /#toasts\[popover\]:not\(:popover-open\) \{ display: none; \}/);
  assert.match(css, /\.chatlog:not\(:has\(> :not\(\.cdebug\)\)\)::before/);
  // Plain look layout/component rules stay folded into style.css
  assert.match(css, /\.top \{[^}]*border-bottom: 1px solid var\(--frame-line\);/);
  assert.match(css, /#padcol \{[^}]*box-shadow: inset -1px 0 0 var\(--frame-line\);/);
  assert.match(css, /#shelf \{[^}]*box-shadow: inset 1px 0 0 var\(--frame-line\);/);
  assert.match(css, /\.cmsg\.user \{[^}]*background: var\(--pane-2\);[^}]*box-shadow: inset 0 0 0 1px var\(--pane-line\);/);
  assert.match(css, /\.cmsg\.agent > \.cprose \{[^}]*background: none;/);
  assert.match(css, /\.composer button\[type=submit\][^{]*\{[^}]*border-radius: var\(--r-pill\);[^}]*background: var\(--ink\);/);
  assert.match(css, /\.shelfitem \{[^}]*border-bottom: 1px solid var\(--pane-line\);/);
  // Strict 3-step UI typography scale (--fs-sm / --fs / --fs-lg) + proportional chat scale: no stray calcs, removed tokens, or ad-hoc weights
  const afterRoot = css.slice(css.indexOf('/* ---- base ---- */'));
  assert.doesNotMatch(afterRoot, /calc\(\d+px \* var\(--uitext/);
  assert.doesNotMatch(css, /--fs-(?:xs|md)\b/);
  assert.doesNotMatch(afterRoot, /font(?:-weight)?:\s*(?:450|550|650|700)\b/);
  assert.match(core, /popover: "manual"/);
  assert.match(core, /stack\.hidePopover\(\);[\s\S]*?stack\.showPopover\(\)/);
});

test('09-composer.js saveProject encodes session names in /project PUT URL', async () => {
  const js = read('deck/static/app/09-composer.js');
  const fn = js.slice(js.indexOf('async function saveProject('), js.indexOf('$("#projform").onsubmit'));
  const calls = [];
  const dlg = { dataset: { name: 'desk/repo name#1' }, close() { dlg.closed = true; } };
  const ctx = {
    $: (s) => s === '#projdlg' ? dlg : {},
    isDraft: () => false,
    patchSession: () => {},
    api: async (m, u, b) => { calls.push({ m, u, b }); },
    poll: () => {},
  };
  vm.createContext(ctx);
  vm.runInContext(`${fn}\nthis.saveProject = saveProject;`, ctx);
  await ctx.saveProject('~/code/proj');
  assert.deepEqual(plain(calls), [{
    m: 'PUT',
    u: '/api/sessions/desk%2Frepo%20name%231/project',
    b: { folder: '~/code/proj' },
  }]);
});

test('07-chat.js splitAttached handles empty user text and sentTo safely decodes malformed URIs', () => {
  const js = read('deck/static/app/07-chat.js');
  const splitSrc = js.slice(js.indexOf('const ATTACHED ='), js.indexOf('function attachedFold('));
  const sendSrc = js.slice(js.indexOf('const SEND_RE ='), js.indexOf('function userBubble('));
  const ctx = { decodeURIComponent, cmdOf: (a) => (typeof a.command === 'string' ? a.command : '') };
  vm.createContext(ctx);
  vm.runInContext(`${splitSrc}\n${sendSrc}\nthis.splitAttached = splitAttached; this.sentTo = sentTo;`, ctx);
  assert.deepEqual(plain(ctx.splitAttached('---\nAttached:\n\n## 1. Doc: A\nbody')), ['', '## 1. Doc: A\nbody']);
  assert.deepEqual(plain(ctx.splitAttached('hi\n\n---\nAttached:\n\n## 1. Doc: A\nbody')), ['hi', '## 1. Doc: A\nbody']);
  assert.deepEqual({ ...ctx.sentTo({ command: 'curl /peer/bad%ZZ/api/agent/sessions/tab%201/send -d \'{"text":"ok"}\'' }, 'home') },
    { to: 'bad%ZZ/tab 1', text: 'ok' });
});

test('08-markdown.js handles CRLF, long backtick fences, shell variables vs KaTeX math, and pipes inside table code', () => {
  const md = read('deck/static/app/08-markdown.js')
    .replace(/^import\s+[\s\S]*?;\s*$/gm, '')
    .replace(/^export\s+\{[^}]*\};\s*$/gm, '');
  const mathCalls = [];
  const ctx = {
    window: {},
    katex: { renderToString: (s, o) => { mathCalls.push(s); return `<KATEX d="${!!o.displayMode}">${s}</KATEX>`; } },
  };
  ctx.window.katex = ctx.katex;
  vm.createContext(ctx);
  vm.runInContext(`${md}\nthis.chatMarkdown = chatMarkdown;`, ctx);

  const crlf = ctx.chatMarkdown('# Title\r\n- item\r\n');
  assert.match(crlf, /class="chd chd-1">Title<\/span>/);
  assert.match(crlf, /class="clitxt">item<\/span>/);
  assert.ok(!crlf.includes('\r'));

  mathCalls.length = 0;
  const mathOut = ctx.chatMarkdown('Use $HOME/$USER and compute $x+1$ today');
  assert.deepEqual(mathCalls, ['x+1']);
  assert.equal(mathOut, 'Use $HOME/$USER and compute <KATEX d="false">x+1</KATEX> today');

  const blockMath = ctx.chatMarkdown('$$E = mc^2$$\n\n| val |\n| --- |\n| $|x|$ |\n\n**$a+b$** and \\$5 and $y$');
  assert.match(blockMath, /<KATEX d="true">E = mc\^2<\/KATEX>/);
  assert.match(blockMath, /<td><KATEX d="false">\|x\|<\/KATEX><\/td>/);
  assert.match(blockMath, /<b><KATEX d="false">a\+b<\/KATEX><\/b> and \\\$5 and <KATEX d="false">y<\/KATEX>/);

  const nestedFence = ctx.chatMarkdown('````markdown\n```\ncode\n```\n````');
  assert.equal((nestedFence.match(/class="ccode"/g) || []).length, 1);
  assert.match(nestedFence, /```\ncode\n```/);

  const tbl = ctx.chatMarkdown('| cmd | out |\n| --- | --- |\n| `a | b` | ok |');
  assert.equal((tbl.match(/<td/g) || []).length, 2);
  assert.match(tbl, /<td><code>a \| b<\/code><\/td><td>ok<\/td>/);
});

test('10-shelf.js turnText walks past .cdebug blocks and outside-click exempts popups/fullread', () => {
  const shelf = read('deck/static/app/10-shelf.js');
  const fn = shelf.slice(shelf.indexOf('function turnText('), shelf.indexOf('async function saveTurn('));
  const userEl = {
    matches: (s) => s === '.cmsg.user',
    querySelector: (s) => s === 'span' ? { textContent: 'Actual prompt' } : null,
  };
  const debugEl = { matches: () => false, previousElementSibling: userEl };
  const turnBar = { previousElementSibling: debugEl };
  const replyEl = {
    blocks: [{ kind: 'text', text: 'Answer text' }],
    matches: () => true,
  };
  const ctx = {
    S: {
      chatView: {
        box: {
          querySelector: (s) => s === '.cturn[data-for="1"]' ? turnBar : null,
          querySelectorAll: (s) => s === ':scope > [data-turn="1"]' ? [replyEl] : [],
        },
      },
    },
  };
  vm.createContext(ctx);
  vm.runInContext(`${fn}\nthis.turnText = turnText;`, ctx);
  assert.deepEqual({ ...ctx.turnText(1, 'turn') }, {
    text: '**You:** Actual prompt\n\nAnswer text',
    title: 'Actual prompt',
  });
  assert.match(shelf, /e\.target\.closest\("dialog, #tabmenu, \.fullread"\)/);
  assert.match(shelf, /const boardVisible = \(\) => S\.view === "board" \|\| \(S\.view === "term" && \(S\.pane\.k === "board"\) && wide\.matches\)/);
  assert.match(read('deck/static/style.css'), /#app\.review :is\(#docpane, #codepane, #webpane, #pluginpane, #chat2pane, #view-screen, #view-board\):not\(\[hidden\]\)/);
});

test('sw.js restricts KEEP to FIXED CDN hosts, excludes deck.apk, and falls back to cache on 5xx', async () => {
  const sw = read('deck/static/sw.js');
  const listeners = {};
  const cacheHits = new Map();
  const fakeCache = {
    keys: async () => [],
    delete: async () => true,
    put: async () => {},
    match: async (req, opts) => {
      cacheHits.set(req.url, opts);
      return { ok: true, status: 200, cached: true, opts };
    },
  };
  const ctx = {
    URL,
    location: { origin: 'https://desk.ts.net' },
    self: {
      skipWaiting: () => {},
      clients: { claim: () => {} },
      addEventListener: (ev, fn) => { listeners[ev] = fn; },
    },
    caches: { open: async () => fakeCache, keys: async () => [] },
    fetch: async () => ({ ok: false, status: 500 }),
  };
  vm.createContext(ctx);
  vm.runInContext(`${sw}\nthis.KEEP = KEEP; this.FIXED = FIXED;`, ctx);

  assert.equal(ctx.FIXED(new URL('https://cdn.jsdelivr.net/npm/foo.js')), true);
  assert.equal(ctx.FIXED(new URL('https://evil.example/foo.js')), false);
  assert.equal(ctx.KEEP(new URL('https://evil.example/foo.js')), false);
  assert.equal(ctx.KEEP(new URL('https://desk.ts.net/static/deck.apk')), false);
  assert.equal(ctx.KEEP(new URL('https://desk.ts.net/static/app/14-start.js?v=2')), true);

  let responded = null;
  listeners.fetch({
    request: { method: 'GET', url: 'https://desk.ts.net/static/app/14-start.js?v=2' },
    respondWith: (p) => { responded = p; },
  });
  const res = await responded;
  assert.equal(res.cached, true);
  assert.deepEqual(plain(cacheHits.get('https://desk.ts.net/static/app/14-start.js?v=2')), { ignoreSearch: true });
});

test('07-chat.js status line supports hiding, chip selection, full words, host alias, and custom format templates', () => {
  const js = read('deck/static/app/07-chat.js');
  const statusFns = js.slice(js.indexOf('const STATUS_DEFAULTS'), js.indexOf('const chatCache'));
  const paneCls = js.slice(js.indexOf('class ChatPane {'), js.indexOf('const paneOfView'));
  const bar = { hidden: false, dataset: {}, kids: [], replaceChildren(...c) { this.kids = c; } };
  const term = { classList: { contains: (c) => c === 'chat' } };
  const say = { hidden: false };
  const ring = { hidden: true, title: '', classList: { toggle() {} }, querySelector: () => null };
  const S = {
    attached: 'workstation/deck',
    sessions: [{ name: 'workstation/deck', host: 'workstation', project: '/home/u/projects/deck' }],
    prefs: { statusbar: true, statusitems: ['model', 'context', 'limits', 'folder', 'host'], statusfmt: '' },
  };
  const ctx = {
    $: (s) => ({ '#agentbar': bar, '#term': term, '#say': say, '#statusring': ring })[s] || null,
    h: (tag, attrs, ...kids) => ({ tag, attrs, text: kids.join('') }),
    wide: { matches: true },
    S,
    get attached() { return S.attached; },
    set attached(v) { S.attached = v; },
    sessions: S.sessions,
    prefs: S.prefs,
    hostLabel: (n) => n === 'workstation' ? 'desktop' : n,
    placeHarness: () => {},
    chatShown: () => null,
    syncToolbarVisibility: () => {},
    chatToEnd: () => {},
    chatStack: () => ({ append() {} }),
    requestAnimationFrame: () => 0,
  };
  vm.createContext(ctx);
  vm.runInContext(`${statusFns}\n${paneCls}\nthis.renderStatusBar = renderStatusBar;`, ctx);
  const ev = { t: 'status', parts: ['opus 4.6 medium', 'ctx 42% 84k/200k', '5h 12%', 'wk 30%', '$0.42'], mode: 'bypassPermissions' };

  ctx.renderStatusBar(ev);
  assert.equal(bar.hidden, false, 'status line must remain visible on PC chats');
  assert.equal(ring.hidden, false);
  assert.equal(bar.dataset.model, 'opus 4.6 medium');
  assert.deepEqual(bar.kids.map((k) => k.text), ['opus 4.6 medium', 'Context 42% 84k/200k', '5-hour 12% used', 'Weekly 30% used', 'deck', 'desktop']);

  // Newer quota limits from a sibling session of the same agent/pool supersede stale cached limits
  ctx.sessions.push(
    { name: 'workstation/g1', host: 'workstation', type: 'agy', project: '/p/a' },
    { name: 'workstation/g2', host: 'workstation', type: 'agy', project: '/p/b' },
    { name: 'workstation/c1', host: 'workstation', type: 'agy', project: '/p/c' },
  );
  ctx.attached = 'workstation/g1';
  ctx.renderStatusBar({ t: 'status', ts: 2000, parts: ['gemini-4-neon', 'high', 'Context 10% used', '5h 23% used', 'wk 73% used'], mode: 'yolo' });
  ctx.attached = 'workstation/g2';
  ctx.renderStatusBar({ t: 'status', ts: 1000, parts: ['orchestrator-neon', 'Context 30% used', '5h 15%', 'wk 71%'], mode: 'yolo' });
  assert.deepEqual(bar.kids.map((k) => k.text), ['orchestrator-neon', 'Context 30% used', '5-hour 23% used', 'Weekly 73% used', 'b', 'desktop']);
  // Separate 3P Claude/GPT quota pool in agy is not overwritten by Gemini limits
  ctx.attached = 'workstation/c1';
  ctx.renderStatusBar({ t: 'status', ts: 1000, parts: ['claude-opus-5-5', 'Context 5% used', '5h 0% used', 'wk 10% used'], mode: 'yolo' });
  assert.deepEqual(bar.kids.map((k) => k.text), ['claude-opus-5-5', 'Context 5% used', '5-hour 0% used', 'Weekly 10% used', 'c', 'desktop']);

  ctx.attached = 'workstation/deck';
  ctx.prefs.statusfmt = '[{host}] {folder} · {model} · {cost}';
  ctx.renderStatusBar(ev);
  assert.equal(bar.hidden, false);
  assert.deepEqual(bar.kids.map((k) => k.text), ['[desktop] deck · opus 4.6 medium · $0.42']);

  ctx.prefs.statusbar = false;
  ctx.renderStatusBar(ev);
  assert.equal(bar.hidden, true);
  assert.equal(ring.hidden, true);
  assert.equal(bar.dataset.model, 'opus 4.6 medium');
});

test('13-settings.js header shows the active site host instead of the follower serving the page', async () => {
  const js = read('deck/static/app/13-settings.js');
  const slice = js.slice(js.indexOf('let hostList ='), js.indexOf('try {\n  const seen ='));
  const hostEl = { textContent: '' };
  const storage = new Map();
  let led = '';
  let power = '';
  const ctx = {
    $: (s) => (s === '#hostname' ? hostEl : null),
    api: async (_m, url) => {
      if (url === '/api/hosts') {
        return {
          current: 'cloud-node',
          alias: 'cloud',
          led: '#558fec',
          palette: ['#558fec', '#f1690e'],
          pad: [],
          hosts: [
            { name: 'desk-node', aka: 'desktop', current: false, led: '#f1690e' },
            { name: 'cloud-node', aka: 'cloud', current: true, led: '#558fec' },
          ],
        };
      }
      if (url === '/api/site') return { writer: 'desk-node', role: 'follower', order: ['desk-node', 'cloud-node'] };
      return {};
    },
    S: { led: '', term: null, remoteHost: '' },
    setPower: (c) => { power = c; },
    termTheme: () => ({}),
    document: { title: '' },
    localStorage: { setItem: (k, v) => storage.set(k, v) },
    loadTabTrash: () => {},
    loadPlugins: () => {},
    warmHostSettings: () => {},
    setPadOrder: () => {},
    renderPad: () => {},
    renderOrder: () => {},
    renderChips: () => {},
    refreshStatusBar: () => {},
    Promise,
    JSON,
  };
  vm.createContext(ctx);
  vm.runInContext(`${slice}\nthis.loadHosts = loadHosts;`, ctx);
  await ctx.loadHosts();
  assert.equal(hostEl.textContent, 'desktop');
  assert.equal(ctx.document.title, 'desktop deck');
  assert.equal(power, '#f1690e');
  assert.deepEqual(JSON.parse(storage.get('deck-name')), { name: 'desktop', led: '#f1690e' });
});

test('10-shelf.js and 11-review.js show AGENTS notes inside Deck files in Shelf', () => {
  const shelf = read('deck/static/app/10-shelf.js');
  const review = read('deck/static/app/11-review.js');
  assert.match(shelf, /deckFold\("agents", "dsub"/);
  assert.match(shelf, /openSkillFile\(`@notes\/\$\{f\}`\)/);
  assert.match(shelf, /"Deck files"\), reload\], \[agents, skills\]\)/);
  assert.match(review, /path\.startsWith\("@notes\/"\) \? path\.slice\(7\) : path/);
});

test('PC Chat view provides a right-edge thin column that expands into a two-chat split pane', () => {
  const html = read('deck/static/index.html');
  const css = read('deck/static/style.css');
  const chat = read('deck/static/app/07-chat.js');
  const prefs = read('deck/static/app/02-prefs.js');
  const tabs = read('deck/static/app/05-tabs.js');

  assert.match(html, /<section id="chat2pane" hidden>[\s\S]*?<button[^>]+id="chat2titlebtn"[\s\S]*?<button[^>]+id="chat2swap"[\s\S]*?<button[^>]+id="chat2close"[\s\S]*?<div id="chat2stack"[\s\S]*?<form id="chat2say"/);
  assert.doesNotMatch(html, /<select id="chat2pick"/);
  assert.match(html, /<aside id="chat2rail" class="chat2rail"[\s\S]*?<button[^>]+id="chat2head"/);
  assert.match(css, /#term,\s*#docpane,\s*#codepane,\s*#webpane,\s*#pluginpane,\s*#chat2pane,/);
  assert.match(css, /#term\.chat,\s*#chat2pane \{[^}]*font: var\(--fs-chat\)\/1\.62 var\(--prose\)/);
  assert.match(css, /:is\(#term,\s*#chat2pane\)\.notools \.ctool/);
  assert.match(css, /#msg,\s*#chat2msg \{[^}]*border: none;[^}]*resize: none;/);
  assert.match(css, /#chat2pane > \.chat2say \.msgfield \{[^}]*background: transparent;[^}]*box-shadow: none;/);
  assert.match(css, /#chat2pane > \.chat2say\.working:not\(\.has-text\) \.msgact button\[type=submit\] \{ display: none; \}/);
  assert.doesNotMatch(css, /activepane|chat2split|pane-focus/);
  assert.match(css, /\.chip\[data-pane\]::after \{/);
  assert.match(css, /#app:not\(\.review\) #chat2rail \{ display: flex; flex: none; width: 30px;/);
  assert.match(css, /#app\.review :is\([^)]*#chat2pane[^)]*\):not\(\[hidden\]\)/);
  assert.match(prefs, /\$\("#chat2pane"\)\?\.classList\.toggle\("notools", S\.prefs\.chattools === false\)/);
  assert.match(prefs, /chat2:\s*\{[\s\S]*?paneId:\s*"#chat2pane"/);
  assert.match(chat, /function enterChat2\(/);
  assert.doesNotMatch(chat, /focusChatPane|chat2Focus|chat2Active|activepane|chat2split|pane-focus/);
  assert.match(chat, /syncToLatest\(\)/);
  assert.match(chat, /syncChat2HasText\(\)/);
  assert.match(chat, /if \(old === mainPane\.view \|\| old === sidePane\.view\) continue;/);
  assert.match(chat, /drawChatBatch\(v, raw, Boolean\(paneOfView\(v\)\)\)/);
  assert.match(tabs, /item\("Open in right pane", \(\) => openChat2\(s\.name\)\)/);
  assert.doesNotMatch(tabs, /focusChatPane|chat2Focus|attachChat2/);
  assert.match(tabs, /\["#chat2pane", \$\("#chat2pane"\), "right"\]/);
});

test('07-chat.js toolBody and notesChange support agy 1.5.22+ capitalized Edits arrays', () => {
  const js = read('deck/static/app/07-chat.js');
  const slice = js.slice(js.indexOf('const TOOL_KEYS ='), js.indexOf('function setToolOut('));
  const h = (tag, attrs, ...kids) => {
    const el = {
      tag,
      attrs: attrs || {},
      kids,
      replaceChildren(...c) { this.kids = c; },
    };
    return el;
  };
  const ctx = { h, S: { prefs: { notesname: 'infra' } }, Uint16Array };
  vm.createContext(ctx);
  vm.runInContext(`${slice}\nthis.toolBody = toolBody; this.notesChange = notesChange;`, ctx);

  const payload = {
    Edits: [
      { Replacement: 'alpha = 10', Target: 'alpha = 1' },
      { Replacement: 'delta = 40', Target: 'delta = 4' },
    ],
    Path: 'C:\\proj\\nums.py',
  };
  const body = ctx.toolBody(payload);
  assert.equal(body.length, 2, 'should render two diff blocks and no raw Edits row');
  assert.ok(body.every((el) => el.tag === 'pre' && el.attrs.class === 'cdiff'));
  assert.ok(!body.some((el) => el.attrs.class === 'ckv'), 'Edits must not appear as a raw key/value row');
  const spans = body.map((pre) => pre.kids.map((s) => [s.attrs.class, s.kids.join('')]));
  assert.deepEqual(plain(spans), [
    [['ddel', 'alpha = 1'], ['dadd', 'alpha = 10']],
    [['ddel', 'delta = 4'], ['dadd', 'delta = 40']],
  ]);

  assert.equal(ctx.notesChange({ Path: 'C:\\Users\\u\\Desktop\\projects\\infra\\AGENTS.md', Edits: payload.Edits }), true);
  assert.equal(ctx.notesChange(payload), false);
});

test('Mode button and /mode slash command are enabled for all permission-capable agents except pi', () => {
  const html = read('deck/static/index.html');
  const prefs = read('deck/static/app/02-prefs.js');
  const composer = read('deck/static/app/09-composer.js');
  const chat = read('deck/static/app/07-chat.js');

  assert.match(html, /button type="button" data-cmd="\/mode" class="chatonly modeonly"/);
  assert.doesNotMatch(html, /data-cmd="\/mode"[^>]*agyonly/);
  assert.match(prefs, /hasMode: Boolean\(curType && curType !== "pi"\)/);
  assert.match(prefs, /cl\.contains\("modeonly"\) && !flags\.hasMode/);
  assert.match(composer, /const hasMode = Boolean\(cur\?\.type && cur\.type !== "pi"\);/);
  assert.match(composer, /name: "mode", desc: "Switch permission or interaction mode", agents: \["agy", "claude", "codex", "opencode", "acp"\], menu: true/);
  assert.match(chat, /"accept-edits": "Accept edits"/);
  assert.match(chat, /"workspace-write": "Workspace write"/);
  assert.match(chat, /"read-only": "Read-only"/);
  assert.match(chat, /default: "Ask"/);
});

test('single-pane PC chat view centers the chat column in the window instead of offsetting by the session column', () => {
  const css = read('deck/static/style.css');

  assert.match(css, /#app:not\(\.review\) \.termwrap \{ --padw: 54px; --railw: 30px; \}/);
  assert.match(css, /#app:not\(\.review\)\.padfullshut \.termwrap:has\(> #padcol\.shut\) \{ --padw: 16px; \}/);
  assert.match(css, /#app:not\(\.review\) \.termwrap:has\(> #padcol:not\(\.shut\)\) \{ --padw: 200px; \}/);
  assert.match(css, /#app:not\(\.review\) #term\.chat \{[\s\S]*--chatshift: calc\(\(var\(--padw\) - var\(--railw\)\) \/ 2\);[\s\S]*--gutter-l: clamp\(28px, calc\(50% - 410px - var\(--chatshift\)\), max\(28px, calc\(100% - 848px\)\)\);[\s\S]*--gutter-r: clamp\(28px, calc\(50% - 410px \+ var\(--chatshift\)\), max\(28px, calc\(100% - 848px\)\)\);/);
  assert.match(css, /\.chatlog \{[^}]*padding: 12px var\(--gutter-r, var\(--gutter\)\) 12px var\(--gutter-l, var\(--gutter\)\);/);
  assert.match(css, /\.tolatest \{[^}]*margin: 0 var\(--gutter-r, var\(--gutter\)\) 10px var\(--gutter-l, var\(--gutter\)\);/);
  assert.match(css, /#say, #term\.chat #say \{ padding: 2px var\(--gutter-r, var\(--gutter\)\) 8px var\(--gutter-l, var\(--gutter\)\); \}/);
  assert.match(css, /#term\.chat > \.agentbar \{[^}]*padding: 0 var\(--gutter-r, var\(--gutter\)\) 0 var\(--gutter-l, var\(--gutter\)\);/);
  assert.match(css, /\.projbar \{[^}]*padding: 3px var\(--gutter-r, var\(--gutter\)\) 3px var\(--gutter-l, var\(--gutter\)\);/);
  assert.match(css, /\.chatsteps \{[^}]*margin: 2px var\(--gutter-r, var\(--gutter\)\) 4px var\(--gutter-l, var\(--gutter\)\);/);
});

test('PC Two-chat view lets users start a new chat in an empty second pane and materializes right-pane drafts', () => {
  const html = read('deck/static/index.html');
  const css = read('deck/static/style.css');
  const chat = read('deck/static/app/07-chat.js');

  assert.match(html, /<div id="chat2empty" class="chat2empty" hidden>[\s\S]*?<button type="button" id="chat2new" class="primary">\+ New chat<\/button>/);
  assert.doesNotMatch(css, /\.chat2empty \{[^}]*pointer-events: none/);
  assert.match(chat, /\$\("#chat2new"\)\?\.addEventListener\("click", \(\) => void openNew\("", false, \{ pane: "chat2" \}\)\);/);
  assert.match(chat, /item\("\+ New chat", \(\) => void openNew\("", false, \{ pane: "chat2" \}\)\)/);
  assert.match(chat, /const wasRight = sidePane\.name === draftName \|\| sidePane\.view === v;/);
  assert.match(chat, /if \(isDraft\(v\.name\)\) \{ submitChat2Draft\(/);
});

test('Board deletion holds optimistic state across stale follower polls and skips redundant DOM rebuilds', () => {
  const js = read('deck/static/app/10-shelf.js');
  const start = js.indexOf('// ---- the board:');
  const end = js.indexOf('let boardType =', start);
  assert.ok(start > 0 && end > start);
  const slice = js.slice(start, end);

  assert.match(slice, /const boardPending = new Map\(\);/);
  assert.match(slice, /const seq = \+\+boardLoadSeq;/);
  assert.match(slice, /if \(seq !== boardLoadSeq\) return;/);
  assert.match(slice, /if \(open && stamp !== boardStamp\)/);

  // Behavioral check: holdBoardDelete + applyPendingBoard keep deleted cards hidden on stale follower responses
  // and release once the server catches up or on failure.
  const helperSlice = js.slice(
    js.indexOf('const boardPending ='),
    js.indexOf('async function loadBoard'),
  );
  const ctx = { Map, Date, Boolean, JSON, boardFilter: 'all', boardCards: [] };
  vm.createContext(ctx);
  vm.runInContext(
    `${helperSlice}\nthis.holdBoardDelete = holdBoardDelete; this.applyPendingBoard = applyPendingBoard; this.boardPending = boardPending;`,
    ctx,
  );

  const done = ctx.holdBoardDelete('c1', 1234.5);
  // Stale response from follower before sync must keep c1 deleted
  const stale = [{ id: 'c1', title: 'A' }, { id: 'c2', title: 'B' }];
  ctx.applyPendingBoard(stale);
  assert.equal(stale[0].deleted, 1234.5);
  assert.equal(stale[1].deleted, undefined);

  // Confirm delete succeeded; still held while follower catches up
  done(true);
  const stillStale = [{ id: 'c1', title: 'A' }];
  ctx.applyPendingBoard(stillStale);
  assert.equal(stillStale[0].deleted, 1234.5);
  assert.equal(ctx.boardPending.has('c1'), true);

  // Once server reflects deletion, pending entry clears automatically
  const synced = [{ id: 'c1', title: 'A', deleted: 1235.0 }];
  ctx.applyPendingBoard(synced);
  assert.equal(synced[0].deleted, 1235.0);
  assert.equal(ctx.boardPending.has('c1'), false);

  // Failed delete clears immediately so card rolls back
  const failDone = ctx.holdBoardDelete('c2', 2000);
  failDone(false);
  const afterFail = [{ id: 'c2', title: 'B' }];
  ctx.applyPendingBoard(afterFail);
  assert.equal(afterFail[0].deleted, undefined);
});

test('expanded PC session column is 200px wide (~80% of 252px) with matching narrow breakpoint and chat centering --padw', () => {
  const css = read('deck/static/style.css');
  assert.match(css, /#padcol:not\(\.shut\) \{ position: relative; inset: auto; width: 200px; margin: 0; box-shadow: inset -1px 0 0 var\(--frame-line\); \}/);
  assert.match(css, /@media \(max-width: 820px\) \{\s*#padcol:not\(\.shut\) \{ width: min\(200px, 34vw\); \}\s*\}/);
  assert.match(css, /#app:not\(\.review\) \.termwrap:has\(> #padcol:not\(\.shut\)\) \{ --padw: 200px; \}/);
  assert.match(css, /@media \(max-width: 820px\) \{[\s\S]*?#app:not\(\.review\) \.termwrap:has\(> #padcol:not\(\.shut\)\) \{ --padw: min\(200px, 34vw\); \}/);
});
