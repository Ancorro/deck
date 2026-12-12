const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const root = path.join(__dirname, '..');
const read = (p) => fs.readFileSync(path.join(root, p), 'utf8');

test('bug report submission keeps current main view instead of calling openSession', async () => {
  const { setupDom, load, tick } = require('./frontend_dom.cjs');
  const { document, window } = setupDom();
  const { S } = await load('app/01-core.js');
  await load('app/14-start.js');
  await tick(10);
  const view = S.view, attached = S.attached;
  document.querySelector('#bugbtn').click();
  assert.equal(document.querySelector('#bug').open, true);
  document.querySelector('#bugtext').value = 'the send button sticks';
  document.querySelector('#bugform').requestSubmit();
  await tick(10);
  assert.deepEqual(window.fetches.find((f) => f.url === '/api/bug')?.body, { report: 'the send button sticks' });
  assert.equal(document.querySelector('#bug').open, false);
  assert.match(document.querySelector('#toasts').textContent, /Bug fixer started/);
  assert.equal(S.view, view, 'submitting a bug must not hijack the main view');
  assert.equal(S.attached, attached);
});

test('side chat (#chat2say) has slash/skills menu, msgmenu, attach, voice mic, harness, model/effort/mode, and status ring', () => {
  const html = read('deck/static/index.html');
  const chat2Say = html.slice(html.indexOf('<form id="chat2say"'), html.indexOf('</form>', html.indexOf('<form id="chat2say"')));
  assert.match(chat2Say, /id="chat2attach"/);
  assert.match(chat2Say, /id="chat2slashmenu"/);
  assert.match(chat2Say, /id="chat2msgmenu"/);
  assert.match(chat2Say, /id="chat2upbtn"/);
  assert.match(chat2Say, /id="chat2upfile"/);
  assert.match(chat2Say, /id="chat2mic"/);
  assert.match(chat2Say, /id="chat2harnessbtn"/);
  assert.match(chat2Say, /data-cmd="\/model"/);
  assert.match(chat2Say, /data-cmd="\/effort"/);
  assert.match(chat2Say, /data-cmd="\/mode"/);
  assert.match(chat2Say, /id="chat2statusring"/);
  // Main chat's .msgbar carries #msgbar so querySelector('.msgbar') never grabs #chat2say's toolbar first.
  assert.match(html, /<div id="msgbar" class="msgbar">/);
  const prefsJs = read('deck/static/app/02-prefs.js');
  assert.doesNotMatch(prefsJs, /\$\("\.msgbar"\)/);
  assert.match(prefsJs, /#msgbar/);
});

test('findMentionQuery, mentionCandidates, and withMentions resolve same-host and remote-host @session mentions', () => {
  const src = read('deck/static/app/09-composer.js');
  const start = src.indexOf('function findMentionQuery(');
  const end = src.indexOf('function applyPaletteItem(', start);
  const block = src.slice(start, end);

  const sessions = [
    { name: 'cloud/current', host: 'cloud', title: 'Current chat', label: 'Claude', type: 'claude', running: true, state: 'your_turn', created: 100 },
    { name: 'cloud/draft-1', host: 'cloud', title: 'Draft', label: 'Claude', type: 'claude', draft: true, running: false, created: 200 },
    { name: 'cloud/ml-run', host: 'cloud', title: 'ML Training Run', label: 'Claude', type: 'claude', running: true, state: 'working', project: '/home/deck/ml', created: 150 },
    { name: 'desk/bug-fix', host: 'desk', title: 'Desktop Bug Fix', label: 'Codex', type: 'codex', running: true, state: 'your_turn', cwd: '/repo/deck', created: 120 },
    { name: 'cloud/term-1', host: 'cloud', title: 'Shell', label: 'Terminal', type: 'terminal', running: true, state: 'idle', created: 50 },
  ];
  const ctx = {
    HOME_HOST: 'cloud',
    AGENT_NAME: { claude: 'Claude', codex: 'Codex', agy: 'Gemini' },
    S: { sessions, prefs: { sessionagents: true } },
    isDraft: (n) => n.includes('draft-'),
    realName: (n) => (n.includes('/') ? n.split('/').slice(1).join('/') : n),
    hostOf: (n) => (n.includes('/') ? n.split('/')[0] : 'cloud'),
    hostLabel: (h) => (h === 'desk' ? 'workstation' : h),
  };
  vm.createContext(ctx);
  vm.runInContext(`${block}\nthis.out = { findMentionQuery, mentionHandle, mentionCandidates, withMentions };`, ctx);
  const { findMentionQuery, mentionCandidates, withMentions } = ctx.out;

  // Caret detection
  assert.deepEqual({ ...findMentionQuery('@ml', 3) }, { q: 'ml', start: 0, end: 3 });
  assert.deepEqual({ ...findMentionQuery('check @bug', 10) }, { q: 'bug', start: 6, end: 10 });
  assert.equal(findMentionQuery('user@example.com', 16), null, 'must not trigger inside email addresses');
  assert.equal(findMentionQuery('@ml done', 8), null, 'must close after whitespace');

  // Candidates exclude self and drafts, search by title/host/name, qualify remote host
  const all = mentionCandidates('cloud/current', '');
  assert.deepEqual([...all.map((x) => x.handle)], ['ml-run', 'desk/bug-fix', 'term-1']);
  const byTitle = mentionCandidates('cloud/current', 'training');
  assert.deepEqual([...byTitle.map((x) => x.handle)], ['ml-run']);
  const byRemote = mentionCandidates('cloud/current', 'workstation');
  assert.deepEqual([...byRemote.map((x) => x.handle)], ['desk/bug-fix']);

  // withMentions appends structured Deck context for local and remote sessions
  const out = withMentions('Ask @ml-run and @desk/bug-fix about @term-1', 'cloud/current');
  assert.match(out, /^Ask @ml-run and @desk\/bug-fix about @term-1\n\n\[Deck: mentioned sessions: /);
  assert.match(out, /@ml-run -> "ML Training Run" \(claude, working, host cloud, folder \/home\/deck\/ml, read GET \/api\/agent\/sessions\/ml-run, send POST \/api\/agent\/sessions\/ml-run\/send\)/);
  assert.match(out, /@desk\/bug-fix -> "Desktop Bug Fix" \(codex, your_turn, host desk, folder \/repo\/deck, read GET \/peer\/desk\/api\/agent\/sessions\/bug-fix, send POST \/peer\/desk\/api\/agent\/sessions\/bug-fix\/send\)/);
  assert.match(out, /@term-1 -> "Shell" \(terminal, idle, host cloud, read GET \/api\/agent\/sessions\/term-1\)/);
  assert.doesNotMatch(out, /\/term-1\/send/, 'terminals are read-only for agents');

  // Slash commands and unknown handles pass through unchanged
  assert.equal(withMentions('/btw @ml-run', 'cloud/current'), '/btw @ml-run');
  assert.equal(withMentions('email foo@bar.com', 'cloud/current'), 'email foo@bar.com');

  // Note when sessionagents is off
  ctx.S.prefs.sessionagents = false;
  const offOut = withMentions('check @ml-run', 'cloud/current');
  assert.match(offOut, /"Agents can see sessions" is off in Deck Settings/);
});

test('07-chat.js strips trailing [Deck: mentioned sessions: ...] from displayed user bubbles', () => {
  const chatJs = read('deck/static/app/07-chat.js');
  assert.match(chatJs, /const DECK_MENTION_NOTE = /);
  assert.match(chatJs, /splitAttached\(stripMentionNote\(text\)\)/);
  // Test the regex directly
  const re = /\n\n\[Deck: mentioned sessions: [^\n]+\]$/;
  const raw = 'Compare with @ml-run\n\n[Deck: mentioned sessions: @ml-run -> "ML" (claude, working, host cloud, read GET /api/agent/sessions/ml-run, send POST /api/agent/sessions/ml-run/send)]';
  assert.equal(raw.replace(re, ''), 'Compare with @ml-run');
});

test('Skill shelf (#skillshelf) supports drag-to-chat insertion and double-click view & edit in #docpane', () => {
  const html = read('deck/static/index.html');
  const css = read('deck/static/style.css');
  const shelfJs = read('deck/static/app/10-shelf.js');
  const reviewJs = read('deck/static/app/11-review.js');
  const composerJs = read('deck/static/app/09-composer.js');
  const prefsJs = read('deck/static/app/02-prefs.js');

  assert.match(html, /<aside id="skillshelf" class="skillshelf shut"/);
  assert.match(html, /id="skillshelfhead"/);
  assert.match(html, /id="skillshelfq"/);
  assert.match(html, /id="skillshelflist"/);
  assert.match(html, /id="docedit"/);
  assert.match(html, /id="docsave"/);
  assert.match(css, /#skillshelf:not\(\[hidden\]\)/);
  assert.match(css, /\.doceditor\s*\{/);
  assert.match(prefsJs, /const sk = \$\("#skillshelf"\);/);
  assert.match(shelfJs, /function renderSkillShelf\(\)/);
  assert.match(shelfJs, /openSkillReview\(mainPath\)/);
  assert.match(shelfJs, /insertSkillIntoChat\(st\.skill, st\.drop\.chat\)/);
  assert.match(reviewJs, /function openSkillReview\(path\)/);
  assert.match(reviewJs, /api\("PUT", "\/api\/skills\/file"/);
  assert.match(composerJs, /function insertSkillIntoChat\(skillName, pane = "main"\)/);
});

test('chat drafts save and restore in both main chat and side chat (#chat2msg)', () => {
  const composerJs = read('deck/static/app/09-composer.js');
  const chatJs = read('deck/static/app/07-chat.js');
  assert.match(composerJs, /function keepChat2Draft\(\)/);
  assert.match(composerJs, /function useChat2Draft\(name\)/);
  assert.match(composerJs, /addEventListener\("beforeunload", keepAllDrafts\)/);
  assert.match(composerJs, /document\.addEventListener\("visibilitychange", \(\) => \{ if \(document\.visibilityState === "hidden"\) keepAllDrafts\(\); \}\)/);
  assert.match(chatJs, /useChat2Draft\(name\)/);
  assert.match(chatJs, /useChat2Draft\(null\)/);
  assert.match(chatJs, /keepChat2Draft\(\)/);
});

test('Skill shelf items have right-click menu with Disable/Enable support', () => {
  const shelfJs = read('deck/static/app/10-shelf.js');
  const composerJs = read('deck/static/app/09-composer.js');
  assert.match(shelfJs, /function skillContextMenu\(/);
  assert.match(shelfJs, /function toggleSkillDisabled\(/);
  assert.match(shelfJs, /saveSetting\(\{ disabled_skills: next \}\)/);
  assert.match(shelfJs, /item\(off \? "Enable" : "Disable"/);
  assert.match(shelfJs, /oncontextmenu: \(e\) => skillContextMenu\(/);
  assert.match(composerJs, /const disabled = new Set\(S\.prefs\.disabled_skills \|\| \[\]\);/);
});
