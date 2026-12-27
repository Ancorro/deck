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
  for (const gone of ['tiptap', '12-editor.js', '/looks/', 'screensettings', 'id="links"', 'id="saves"', 'id="boardcork"']) {
    assert.ok(!html.includes(gone), `index.html should not reference removed ${gone}`);
  }
  assert.match(css, /#toasts \{[^}]*z-index: 70;[^}]*margin: 0; padding: 0; border: none; background: transparent;/);
  assert.match(css, /#toasts\[popover\]:not\(:popover-open\) \{ display: none; \}/);
  assert.match(css, /\.chatlog:not\(:has\(> :not\(\.cdebug\)\)\)::before/);
  assert.match(css, /\.top \{[^}]*border-bottom: 1px solid var\(--frame-line\);/);
  assert.match(css, /#padcol \{[^}]*box-shadow: inset -1px 0 0 var\(--frame-line\);/);
  assert.match(css, /#shelf \{[^}]*box-shadow: inset 1px 0 0 var\(--frame-line\);/);
  assert.match(css, /\.cmsg\.user \{[^}]*background: var\(--pane-2\);[^}]*box-shadow: inset 0 0 0 1px var\(--pane-line\);/);
  assert.match(css, /\.cmsg\.agent > \.cprose \{[^}]*background: none;/);
  assert.match(css, /\.composer button\[type=submit\][^{]*\{[^}]*border-radius: var\(--r-pill\);[^}]*background: var\(--ink\);/);
  assert.match(css, /\.shelfitem \{[^}]*border-bottom: 1px solid var\(--pane-line\);/);
  const afterRoot = css.slice(css.indexOf('/* ---- base ---- */'));
  assert.doesNotMatch(afterRoot, /calc\(\d+px \* var\(--uitext/);
  assert.doesNotMatch(css, /--fs-(?:xs|md)\b/);
  assert.doesNotMatch(afterRoot, /font(?:-weight)?:\s*(?:450|550|650|700)\b/);
  assert.match(core, /popover: "manual"/);
  assert.match(core, /stack\.hidePopover\(\);[\s\S]*?stack\.showPopover\(\)/);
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

test('the review layout shows the side panes', () => {
  assert.match(read('deck/static/style.css'), /#app\.review :is\(#docpane, #codepane, #webpane, #pluginpane, #custompane, #pagepane, #chat2pane, #view-screen\):not\(\[hidden\]\)/);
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
    modelLabel: (_agent, m) => m, agentEfforts: () => [], readKey: () => '', writeKey: () => {},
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
  const core = read('deck/static/app/01-core.js');
  const names = core.slice(core.indexOf('const MODEL_WORDS'), core.indexOf('const draftSessions'));
  vm.runInContext(`${names}\n${statusFns}\n${paneCls}\nthis.renderStatusBar = (ev) => mainPane.renderStatus(ev);`, ctx);
  const ev = { t: 'status', parts: ['opus 4.6 medium', 'ctx 42% 84k/200k', '5h 12%', 'wk 30%', '$0.42'], mode: 'bypassPermissions' };

  ctx.renderStatusBar(ev);
  assert.equal(bar.hidden, false, 'status line must remain visible on PC chats');
  assert.equal(ring.hidden, false);
  assert.equal(bar.dataset.model, 'opus 4.6 medium');
  assert.deepEqual(bar.kids.map((k) => k.text), ['Opus 4.6 Medium', 'Context 42% 84k/200k', '5-hour 12% used', 'Weekly 30% used', 'deck', 'desktop']);

  ctx.sessions.push(
    { name: 'workstation/g1', host: 'workstation', type: 'agy', project: '/p/a' },
    { name: 'workstation/g2', host: 'workstation', type: 'agy', project: '/p/b' },
    { name: 'workstation/c1', host: 'workstation', type: 'agy', project: '/p/c' },
  );
  ctx.attached = 'workstation/g1';
  ctx.renderStatusBar({ t: 'status', ts: 2000, parts: ['gemini-4-neon', 'high', 'Context 10% used', '5h 23% used', 'wk 73% used'], mode: 'yolo' });
  ctx.attached = 'workstation/g2';
  ctx.renderStatusBar({ t: 'status', ts: 1000, parts: ['Orchestrator (Neon)', 'Context 30% used', '5h 15%', 'wk 71%'], mode: 'yolo' });
  assert.deepEqual(bar.kids.map((k) => k.text), ['Orchestrator (Neon)', 'Context 30% used', '5-hour 23% used', 'Weekly 73% used', 'b', 'desktop']);
  ctx.attached = 'workstation/c1';
  ctx.renderStatusBar({ t: 'status', ts: 1000, parts: ['claude-opus-5-5', 'Context 5% used', '5h 0% used', 'wk 10% used'], mode: 'yolo' });
  assert.deepEqual(bar.kids.map((k) => k.text), ['Opus 5.5', 'Context 5% used', '5-hour 0% used', 'Weekly 10% used', 'c', 'desktop']);

  const soon = new Date(Date.now() + 3 * 864e5), past = new Date(Date.now() - 3 * 864e5);
  ctx.renderStatusBar({ t: 'status', ts: 5000, parts: ['claude-opus-5-5', `5h 9% used, resets ${past.toISOString()}`, `wk 10% used, resets ${soon.toISOString()}`], mode: 'yolo' });
  const at = (d) => `${d.toLocaleDateString([], { weekday: 'short' })} ${d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })}`;
  assert.deepEqual(bar.kids.map((k) => k.text).filter((t) => /%/.test(t)),
    [`5-hour 9% used, reset ${at(past)}`, `Weekly 10% used, resets ${at(soon)}`], 'limits say when they reset, in local time');

  ctx.attached = 'workstation/deck';
  ctx.prefs.statusfmt = '[{host}] {folder} · {model} · {cost}';
  ctx.renderStatusBar(ev);
  assert.equal(bar.hidden, false);
  assert.deepEqual(bar.kids.map((k) => k.text), ['[desktop] deck · opus 4.6 medium · $0.42']);

  ctx.prefs.statusbar = false;
  ctx.renderStatusBar(ev);
  assert.equal(bar.hidden, true);
  assert.equal(ring.hidden, false, 'usage ring stays available when the extra bottom status line is off');
  assert.equal(bar.dataset.model, 'opus 4.6 medium');

  // Desktop chats omit status line items that are already shown on visible #msgbar buttons.
  ctx.prefs.statusbar = true;
  ctx.prefs.statusfmt = '';
  ctx.prefs.statusitems = ['model', 'context', 'limits', 'cost', 'mode', 'folder', 'host', 'other'];
  const shownBtn = () => ({ hidden: false, classList: { contains: () => false }, dataset: {} });
  const msgbar = {
    querySelector: (sel) => ({
      'button[data-cmd="/model"]': shownBtn(),
      'button[data-cmd="/mode"]': shownBtn(),
      '.folderbtn': shownBtn(),
      'button[data-cmd="/effort"]': shownBtn(),
      'button[data-cmd="/planner"]': shownBtn(),
      'button[data-cmd="/executor"]': shownBtn(),
    })[sel] || null,
  };
  ctx.$ = (s) => ({ '#agentbar': bar, '#term': term, '#say': say, '#statusring': ring, '#msgbar': msgbar })[s] || null;
  ctx.attached = 'workstation/g1';
  ctx.renderStatusBar({
    t: 'status',
    ts: 3000,
    parts: ['gemini-pro-orchestrator-neon', 'plan: Neon (XHigh)', 'exec: Helium (High)', 'high', 'Context 18% used', '5h 23% used', 'wk 73% used', '$0.42', 'custom-note'],
    mode: 'yolo',
    orchestrator: true,
  });
  assert.equal(bar.hidden, false);
  assert.deepEqual(
    bar.kids.map((k) => k.text),
    ['Context 18% used', '5-hour 23% used', 'Weekly 73% used', '$0.42', 'desktop', 'custom-note'],
    'desktop status line omits model, mode, folder, effort, planner, and executor already on #msgbar',
  );
});

test('a role nobody picked shows High, or the highest effort its model has', () => {
  const js = read('deck/static/app/07-chat.js');
  const src = js.slice(js.indexOf('const EFFORT_LABELS'), js.indexOf('const EFFORT_RE')) + js.slice(js.indexOf('function presetEffort'), js.indexOf('/** @param {string} p @returns {string} */'));
  const label = (val, efforts) => vm.runInNewContext(`${src}; presetEffort(${JSON.stringify(val)})`, { agentEfforts: () => efforts });
  assert.equal(label('Helium (Default)', ['low', 'medium', 'high', 'xhigh']), 'Helium (High, default)');
  assert.equal(label('Helium (Default)', []), 'Helium (High, default)');
  assert.equal(label('Tiny (Default)', ['low', 'medium']), 'Tiny (Medium, default)');
  assert.equal(label('Neon (XHigh)', ['low', 'high']), 'Neon (XHigh)', 'a picked effort stays as it is');
});

test('11-review.js names an AGENTS note without its @notes/ prefix', () => {
  const review = read('deck/static/app/11-review.js');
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
  assert.match(composer, /syncToolbarVisibility\(document\.querySelectorAll\("#harness \.chatonly"\)/);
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
  assert.match(css, /#app:not\(\.review\) \.termwrap:has\(> #padcol:not\(\.shut\)\) \{ --padw: var\(--padcolw, 200px\); \}/);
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
  assert.match(chat, /\$\("#chat2new"\)\?\.addEventListener\("click", \(\) => newChat2\(\)\);/);
  assert.match(chat, /item\("", \(\) => newChat2\(\)\)/);
  assert.match(chat, /const wasRight = sidePane\.name === draftName \|\| sidePane\.view === v;/);
  assert.match(chat, /if \(isDraft\(v\.name\)\) \{ submitChat2Draft\(/);
});

test('a new split chat opens on the host of the chat beside it, not on the host serving Deck', () => {
  const chat = read('deck/static/app/07-chat.js');
  const src = chat.slice(chat.indexOf('function chat2NewHost()'), chat.indexOf('$("#chat2new")?.addEventListener("click"'));
  const run = (attached, right, sessions) => {
    const calls = [];
    new Function('S', 'sidePane', 'HOME_HOST', 'hostOf', 'openNew', `${src}\nnewChat2();`)(
      { attached, sessions }, { name: right }, 'cloud', (n) => n.split('/')[0], (...a) => calls.push(a));
    return calls[0];
  };
  const rows = [{ name: 'desk/a' }, { name: 'cloud/b' }, { name: 'laptop/c', offline: true }];
  assert.deepEqual(run('desk/a', 'cloud/b', rows), ['desk', false, { pane: 'chat2' }]);
  assert.equal(run('laptop/c', 'desk/a', rows)[0], 'desk');
  assert.equal(run(null, '', rows)[0], 'cloud');
});

test('long menus scroll instead of squashing their rows', () => {
  assert.match(read('deck/static/style.css'), /\.hpop > button, \.msgmenu > button \{ flex: none; \}/);
});

test('expanded PC session column is 200px wide (~80% of 252px) with matching narrow breakpoint and chat centering --padw', () => {
  const css = read('deck/static/style.css');
  assert.match(css, /#padcol:not\(\.shut\) \{ position: relative; inset: auto; width: var\(--padcolw, 200px\); margin: 0; box-shadow: inset -1px 0 0 var\(--frame-line\); \}/);
  assert.match(css, /@media \(max-width: 820px\) \{\s*#padcol:not\(\.shut\) \{ width: min\(var\(--padcolw, 200px\), 34vw\); \}\s*\}/);
  assert.match(css, /#app:not\(\.review\) \.termwrap:has\(> #padcol:not\(\.shut\)\) \{ --padw: var\(--padcolw, 200px\); \}/);
  assert.match(css, /@media \(max-width: 820px\) \{[\s\S]*?#app:not\(\.review\) \.termwrap:has\(> #padcol:not\(\.shut\)\) \{ --padw: min\(var\(--padcolw, 200px\), 34vw\); \}/);
});

test('07-chat.js renders Deck auto-concatenated notes visibly inside user bubbles for both old and new headers', () => {
  const js = read('deck/static/app/07-chat.js');
  const css = read('deck/static/style.css');
  const slice = js.slice(js.indexOf('const DECK_ATTACHED_NOTE ='), js.indexOf('/** @param {number} n @param {ChatView | null} [v] */'));
  const h = (tag, attrs, ...kids) => ({ tag, attrs: attrs || {}, kids });
  const ctx = { h };
  vm.createContext(ctx);
  vm.runInContext(`${slice}\nthis.parseConcatNotes = parseConcatNotes; this.concatFold = concatFold;`, ctx);

  const oldRaw = 'explain this\n\n[Deck: attached note from agent in infra-hook/h1]\nInfra rules updated\n[/Deck: attached note]';
  const newRaw = 'explain this\n\n[Deck: attached note (auto-concatenated by Deck, separate from user message) from agent in infra-hook/h1]\ndiff line\n[/Deck: attached note]';
  assert.deepEqual(plain(ctx.parseConcatNotes(oldRaw)), [{ label: 'agent in infra-hook/h1', text: 'Infra rules updated' }]);
  assert.deepEqual(plain(ctx.parseConcatNotes(newRaw)), [{ label: 'agent in infra-hook/h1', text: 'diff line' }]);

  const el = ctx.concatFold(newRaw);
  assert.equal(el.tag, 'details');
  assert.equal(el.attrs.class, 'cattached cconcat');
  assert.equal(el.kids[0].kids[0], 'Concatenated by Deck (1): agent in infra-hook/h1');
  assert.equal(el.kids[1].kids[0], 'diff line');
  assert.match(css, /\.cmsg\.user > details\.cconcat \{/);
  assert.match(js, /userBubble\(ev\.text, ev\.ts, peerFrom, ev\.raw \|\| ""\)/);
});

test('A2A outgoing, incoming, and queued messages render Markdown while human prompts stay plain text', () => {
  const js = read('deck/static/app/07-chat.js');
  const mdSrc = read('deck/static/app/08-markdown.js')
    .replace(/^import\s+[\s\S]*?;\s*$/gm, '')
    .replace(/^export\s+\{[^}]*\};\s*$/gm, '');
  const shelfJs = read('deck/static/app/10-shelf.js');

  const mdCtx = { window: {} };
  vm.createContext(mdCtx);
  vm.runInContext(`${mdSrc}\nthis.chatMarkdown = chatMarkdown;`, mdCtx);

  const h = (tag, attrs = {}, ...kids) => {
    const dataset = {};
    for (const [k, v] of Object.entries(attrs)) {
      if (k.startsWith('data-') && v != null) dataset[k.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase())] = String(v);
    }
    const classes = new Set(String(attrs.class || '').split(/\s+/).filter(Boolean));
    const el = {
      tag, attrs, dataset, innerHTML: '',
      kids: kids.flat().filter((x) => x !== '' && x != null && x !== false),
      classList: {
        contains: (c) => classes.has(c),
        add: (c) => { classes.add(c); },
        remove: (c) => { classes.delete(c); },
        toggle: (c, on) => { const next = on ?? !classes.has(c); if (next) classes.add(c); else classes.delete(c); return next; },
      },
      removeAttribute(k) { delete attrs[k]; },
      querySelector(sel) {
        if (sel === '.cout') return this.kids.find((k) => k?.attrs?.class === 'cout') || null;
        if (sel === 'span') return this.kids.find((k) => k?.tag === 'span') || null;
        if (sel === '.cfrom') return this.kids.find((k) => k?.attrs?.class === 'cfrom') || null;
        return null;
      },
    };
    return el;
  };

  const proseSlice = js.slice(js.indexOf('function proseEl('), js.indexOf('function askDone('));
  const queueSlice = js.slice(js.indexOf('const flatText ='), js.indexOf('function dropMatchingSending('));
  const peerSlice = js.slice(js.indexOf('const AGENT_FROM ='), js.indexOf('function foldable('))
    + '\n' + js.slice(js.indexOf('const DECK_MENTION_NOTE ='), js.indexOf('/** @param {number} n @param {ChatView | null} [v] */'));

  const ctx = {
    h,
    CSS: { escape: (s) => s },
    Element: class FakeElement {},
    HTMLElement: class FakeHTMLElement {},
    S: { prefs: {}, sessions: [] },
    HOME_HOST: 'home',
    chatBatch: false,
    sendNowNext: null,
    sidePane: { view: null },
    chatMarkdown: mdCtx.chatMarkdown,
    hostOf: () => 'home',
    hostLabel: (x) => x,
    cmdOf: (a) => (typeof a.command === 'string' ? a.command : ''),
    notesChange: () => false,
    restoreToolOutput: () => {},
    toolDetailsEl: (n) => h('details', { class: 'ctool' }, n),
    thinkBlock: (t) => h('div', { class: 'cthink' }, t),
    chatFile: () => h('div', { class: 'cfile' }),
    stepsWidget: () => h('details', { class: 'csteps' }),
    openSession: () => {},
    stampTime: () => '12:00 PM',
    getSelection: () => ({ isCollapsed: true }),
    foldable: () => true,
    copyText: async () => {},
    toast: () => {},
    editInBox: () => {},
    $: () => null,
  };
  vm.createContext(ctx);
  vm.runInContext(`${proseSlice}\n${queueSlice}\n${peerSlice}\nthis.toolBlock = toolBlock; this.userBubble = userBubble; this.handleQueued = handleQueued; this.sentTo = sentTo;`, ctx);

  // 1. Outgoing A2A (.csent) renders Markdown in .cprose, while empty text stays a fallback span
  const view = { name: 'home/s1', tools: new Map(), box: { querySelectorAll: () => [], append(el) { (this.items ||= []).push(el); } } };
  const mdText = '## Handoff\n- **Status**: `ready`\n- Check https://example.com';
  const sentEl = ctx.toolBlock(view, {
    kind: 'tool', id: 't1', name: 'Bash',
    args: { command: `curl -s http://127.0.0.1:8787/api/agent/sessions/s2/send -d '${JSON.stringify({ text: mdText, from: 'home/s1' })}'` },
  });
  assert.equal(sentEl.attrs.class, 'csent');
  assert.equal(sentEl.kids[1].attrs.class, 'cprose');
  assert.match(sentEl.kids[1].innerHTML, /<span class="chd chd-2">Handoff<\/span>/);
  assert.match(sentEl.kids[1].innerHTML, /<b>Status<\/b>: <code>ready<\/code>/);
  assert.match(sentEl.kids[1].innerHTML, /<a href="https:\/\/example\.com"/);

  const fallbackSent = ctx.toolBlock(view, {
    kind: 'tool', id: 't2', name: 'Bash',
    args: { command: 'curl -s http://127.0.0.1:8787/api/agent/sessions/s2/send -d "$PAYLOAD"' },
  });
  assert.equal(fallbackSent.kids[1].tag, 'span');
  assert.equal(fallbackSent.kids[1].kids[0], '(message in the command)');

  // Multi-line heredoc JSON in sentTo preserves newlines and unescapes quotes
  const heredocParsed = ctx.sentTo({
    command: 'curl /api/agent/sessions/s2/send -d \'{\n"text": "**hi** \\"there\\"\\nnext",\n"from": "home/s1"\n}\'',
  }, 'home');
  assert.equal(heredocParsed.text, '**hi** "there"\nnext');

  // 2. Incoming A2A (.cpeer) renders Markdown in .cprose and preserves raw data-said, while human prompts stay plain span
  const peerEl = ctx.userBubble(mdText, 1700000000, 'agent in home/s0', '');
  assert.equal(peerEl.attrs.class, 'cmsg user cpeer');
  assert.equal(peerEl.dataset.said, mdText);
  assert.equal(peerEl.kids[0].attrs.class, 'cprose');
  assert.match(peerEl.kids[0].innerHTML, /<b>Status<\/b>/);

  // Clicking a link or button inside .cpeer does not toggle .open
  const fakeLink = Object.assign(new ctx.Element(), { closest: (sel) => (sel.includes('a') ? {} : null) });
  peerEl.attrs.onclick({ target: fakeLink });
  assert.equal(peerEl.classList.contains('open'), false);
  peerEl.attrs.onclick({ target: null });
  assert.equal(peerEl.classList.contains('open'), true);

  const humanEl = ctx.userBubble('**not bold** <tag>', 1700000000, '', '');
  assert.equal(humanEl.attrs.class, 'cmsg user');
  assert.equal(humanEl.kids[0].tag, 'span');
  assert.equal(humanEl.kids[0].kids[0], '**not bold** <tag>');

  // 3. Queued incoming A2A renders Markdown in .cprose, while queued user message stays span
  ctx.handleQueued(view, { t: 'queued', id: 'q1', text: '**queued md**', keys: [], from: 'agent in home/s0' });
  ctx.handleQueued(view, { t: 'queued', id: 'q2', text: '**queued plain**', keys: [] });
  assert.equal(view.box.items[0].kids[0].attrs.class, 'cprose');
  assert.match(view.box.items[0].kids[0].innerHTML, /<b>queued md<\/b>/);
  assert.equal(view.box.items[1].kids[0].tag, 'span');
  assert.equal(view.box.items[1].kids[0].kids[0], '**queued plain**');

  // 4. turnText in 10-shelf.js uses dataset.said so Copy/Save turn preserves full A2A Markdown
  assert.match(shelfJs, /head\.dataset\.said/);
});

test('every agent uses an SVG symbol logo from index.html and has a .t-<id> tint rule', () => {
  const html = fs.readFileSync(path.join(root, 'deck/static/index.html'), 'utf8');
  const css = fs.readFileSync(path.join(root, 'deck/static/style.css'), 'utf8');
  const core = fs.readFileSync(path.join(root, 'deck/static/app/01-core.js'), 'utf8');
  const agents = ['claude', 'codex', 'opencode', 'pi', 'agy', 'acp'];
  const nodes = [];
  const doc = {
    createElementNS: (ns, tag) => {
      const attrs = {};
      const el = {
        ns, tag, attrs, children: [],
        setAttribute: (k, v) => { attrs[k] = v; },
        append: (...kids) => { el.children.push(...kids); },
      };
      nodes.push(el);
      return el;
    },
  };
  const fnSrc = core.slice(core.indexOf('function icon('), core.indexOf('const TINTS ='));
  const icon = vm.runInNewContext(`(document, ICON) => {\n${fnSrc}\nreturn icon;\n}`)(doc, { shell: '›_', terminal: '$', computer: '▭' });

  for (const id of agents) {
    assert.match(html, new RegExp(`<symbol id="logo-${id}" viewBox="[^"]+">`), `missing #logo-${id}`);
    assert.match(css, new RegExp(`\\.t-${id}\\b`), `missing .t-${id} in style.css`);
    const el = icon(id);
    assert.equal(el.tag, 'svg', `${id} should render an svg`);
    assert.equal(el.attrs.class, 'logo');
    assert.equal(el.children[0].tag, 'use');
    assert.equal(el.children[0].attrs.href, `#logo-${id}`);
  }
  assert.equal(icon('shell'), '›_');
  assert.equal(icon('terminal'), '$');
});
