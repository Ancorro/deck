const test = require('node:test');
const assert = require('node:assert/strict');
const { setupDom, load, tick, Ev } = require('./frontend_dom.cjs');

const NOTE = { id: 'n1', kind: 'turn', title: 'A turn', text: 'short' };
const CUT = { id: 'c1', kind: 'turn', title: 'Long', text: 'first part', cut: 9000 };
const PDF = { id: 'p1', kind: 'doc', title: 'paper.pdf', text: '(paper.pdf)', file: { name: 'paper.pdf', type: 'application/pdf', host: 'other' } };
const SKILLS = {
  path: '/home/me/skills',
  skills: [{ name: 'reports', description: 'Write reports', files: ['SKILL.md', 'ref/style.md'] }, { name: 'zeta', files: ['SKILL.md'] }],
  notes: { path: '/home/me/infra', files: ['AGENTS.md', 'hosts/desk.md'] },
};

let answer = () => undefined;
const { document, window } = setupDom({ fetch: (m, url, body) => answer(m, url, body) });
let S, shelf, core, composer, chat;
const ready = (async () => {
  core = await load('app/01-core.js');
  ({ S } = core);
  await load('app/14-start.js');
  shelf = await load('app/10-shelf.js');
  composer = await load('app/09-composer.js');
  chat = await load('app/07-chat.js');
  await tick(10);
})();
const el = (sel) => document.querySelector(sel);
const all = (sel) => document.querySelectorAll(sel);
const asked = (method, pattern) => window.fetches.filter((f) => f.method === method && pattern.test(f.url));
const button = (root, text) => root.querySelectorAll('button').find((b) => b.textContent === text);
const card = (id) => el(`#shelflist details[data-id="${id}"]`);
async function showShelf(items, extra = () => undefined) {
  answer = (m, url, body) => extra(m, url, body) ?? (url === '/api/shelf' ? items
    : url === '/api/shelf/c1' ? { ...CUT, text: 'first part and the rest', cut: undefined } : undefined);
  await shelf.loadShelf();
  await tick(5);
}
function drag(from, over, { y = 5 } = {}) {
  document.elementFromPoint = () => over;
  from.dispatchEvent(new Ev('pointerdown', { button: 0, pointerId: 1, pointerType: 'mouse', clientX: 0, clientY: 0 }));
  window.dispatchEvent(new Ev('pointermove', { pointerId: 1, clientX: 40, clientY: y }));
  window.dispatchEvent(new Ev('pointerup', { pointerId: 1, clientX: 40, clientY: y }));
}

test('saving a turn sends its prompt, replies and tool calls, past a debug block, with the model', async () => {
  await ready;
  const box = document.createElement('div');
  const user = document.createElement('div');
  user.className = 'cmsg user';
  user.append(Object.assign(document.createElement('span'), { textContent: 'Actual prompt' }));
  const debug = Object.assign(document.createElement('div'), { className: 'cdebug' });
  const bar = Object.assign(document.createElement('button'), { className: 'cturn' });
  bar.setAttribute('data-for', '1');
  const reply = document.createElement('div');
  reply.setAttribute('data-turn', '1');
  reply.blocks = [{ kind: 'text', text: 'Answer text' }, { kind: 'tool', id: 't1', name: 'Bash', args: { command: 'ls' } }];
  const out = Object.assign(document.createElement('pre'), { className: 'cout', textContent: 'a.txt' });
  const tool = document.createElement('div');
  tool.append(out);
  box.append(user, debug, bar, reply);
  const v = { name: 'home/deck-1', box, tools: new Map([['t1', tool]]), lastStatus: { t: 'status', parts: ['opus'] } };
  const btn = document.createElement('button');
  await shelf.saveTurn(1, 'turn', btn, v);
  const sent = asked('POST', /^\/api\/shelf$/).at(-1).body;
  assert.deepEqual(sent, { kind: 'turn', text: '**You:** Actual prompt\n\nAnswer text\n\n**Bash** `ls`\n```\na.txt\n```',
    title: 'Actual prompt', session: 'home/deck-1', model: 'opus' });
  assert.equal(btn.textContent, 'Saved ✓');
  await shelf.saveTurn(1, 'nl', btn, v);
  assert.equal(asked('POST', /^\/api\/shelf$/).at(-1).body.text, 'Answer text');
});

test('copying a turn or its messages writes the right text to the clipboard without saving', async () => {
  await ready;
  const copied = [];
  const origWrite = window.navigator.clipboard.writeText;
  const origSecure = window.isSecureContext;
  window.isSecureContext = true;
  window.navigator.clipboard.writeText = async (t) => { copied.push(t); };
  try {
    const box = document.createElement('div');
    const user = document.createElement('div');
    user.className = 'cmsg user';
    user.append(Object.assign(document.createElement('span'), { textContent: 'Actual prompt' }));
    const bar = Object.assign(document.createElement('button'), { className: 'cturn' });
    bar.setAttribute('data-for', '1');
    const reply = document.createElement('div');
    reply.setAttribute('data-turn', '1');
    reply.blocks = [{ kind: 'text', text: 'Answer text' }, { kind: 'tool', id: 't1', name: 'Bash', args: { command: 'ls' } }];
    const out = Object.assign(document.createElement('pre'), { className: 'cout', textContent: 'a.txt' });
    const tool = document.createElement('div');
    tool.append(out);
    box.append(user, bar, reply);
    const v = { name: 'home/deck-1', box, tools: new Map([['t1', tool]]) };
    const beforePosts = asked('POST', /^\/api\/shelf$/).length;
    const turnBtn = Object.assign(document.createElement('button'), { textContent: 'Copy turn' });
    await shelf.copyTurn(1, 'turn', turnBtn, v);
    assert.equal(copied.at(-1), '**You:** Actual prompt\n\nAnswer text\n\n**Bash** `ls`\n```\na.txt\n```');
    assert.equal(turnBtn.textContent, 'Copied ✓');
    const msgBtn = Object.assign(document.createElement('button'), { textContent: 'Copy messages' });
    await shelf.copyTurn(1, 'nl', msgBtn, v);
    assert.equal(copied.at(-1), 'Answer text');
    assert.equal(msgBtn.textContent, 'Copied ✓');
    assert.equal(asked('POST', /^\/api\/shelf$/).length, beforePosts);
  } finally {
    window.navigator.clipboard.writeText = origWrite;
    window.isSecureContext = origSecure;
  }
});

test('on a phone, copying or saving a turn or messages asks for a second tap first', async () => {
  await ready;
  const copied = [];
  const origWrite = window.navigator.clipboard.writeText;
  const origSecure = window.isSecureContext;
  window.isSecureContext = true;
  window.navigator.clipboard.writeText = async (t) => { copied.push(t); };
  window.localStorage.setItem('deck-pc', '0');
  try {
    const box = document.createElement('div');
    const user = document.createElement('div');
    user.className = 'cmsg user';
    user.append(Object.assign(document.createElement('span'), { textContent: 'Phone prompt' }));
    const bar = Object.assign(document.createElement('button'), { className: 'cturn' });
    bar.setAttribute('data-for', '1');
    const reply = document.createElement('div');
    reply.setAttribute('data-turn', '1');
    reply.blocks = [{ kind: 'text', text: 'Phone reply' }];
    box.append(user, bar, reply);
    const v = { name: 'home/deck-1', box, tools: new Map(), lastStatus: { t: 'status', parts: ['opus'] } };
    for (const [kind, label] of [['turn', 'Save turn'], ['nl', 'Save messages']]) {
      const btn = Object.assign(document.createElement('button'), { textContent: label });
      const before = asked('POST', /^\/api\/shelf$/).length;
      await shelf.saveTurn(1, kind, btn, v);
      assert.equal(asked('POST', /^\/api\/shelf$/).length, before);
      assert.equal(btn.textContent, 'Tap again');
      await shelf.saveTurn(1, kind, btn, v);
      assert.equal(asked('POST', /^\/api\/shelf$/).length, before + 1);
      assert.equal(btn.textContent, 'Saved ✓');
    }
    for (const [kind, label] of [['turn', 'Copy turn'], ['nl', 'Copy messages']]) {
      const btn = Object.assign(document.createElement('button'), { textContent: label });
      const before = copied.length;
      await shelf.copyTurn(1, kind, btn, v);
      assert.equal(copied.length, before);
      assert.equal(btn.textContent, 'Tap again');
      await shelf.copyTurn(1, kind, btn, v);
      assert.equal(copied.length, before + 1);
      assert.equal(btn.textContent, 'Copied ✓');
    }
  } finally {
    window.localStorage.removeItem('deck-pc');
    window.navigator.clipboard.writeText = origWrite;
    window.isSecureContext = origSecure;
  }
});

test('an opened card has its Copy row above its text, and a cut card is asked for whole', async () => {
  await ready;
  await showShelf([NOTE, CUT]);
  const c = card('c1');
  c.open = true;
  c.dispatchEvent(new Ev('toggle', { bubbles: false }));
  await tick(5);
  const kids = c.children.map((x) => x.className || x.localName);
  assert.deepEqual(kids.slice(0, 3), ['summary', 'shelfacts', 'cprose']);
  assert.equal(button(c, 'Copy').textContent, 'Copy');
  assert.ok(asked('GET', /^\/api\/shelf\/c1$/).length > 0);
  assert.match(c.querySelector('.cprose').innerHTML, /first part and the rest/);
});

test('a card deletes on a second tap; the trash restores or deletes forever', async () => {
  await ready;
  await showShelf([NOTE, { ...PDF, id: 'gone', deleted: 5 }]);
  const bin = card('n1').querySelector('.shelfdel');
  bin.click();
  assert.equal(asked('DELETE', /^\/api\/shelf\/n1$/).length, 0);
  assert.ok(bin.classList.contains('armed'));
  bin.click();
  await tick(5);
  assert.equal(asked('DELETE', /^\/api\/shelf\/n1$/).length, 1);
  const trash = el('#shelflist .shelftrash');
  assert.match(trash.querySelector('summary').textContent, /Trash \(1\)/);
  button(trash, 'Restore').click();
  button(trash, 'Delete forever').click();
  await tick(5);
  assert.equal(asked('POST', /^\/api\/shelf\/gone\/restore$/).length, 1);
  assert.equal(asked('DELETE', /^\/api\/shelf\/gone\?forever=1$/).length, 1);
});

test('a PDF card on a PC has Review and Download; Download saves the file from the host that has it', async () => {
  await ready;
  await showShelf([PDF], (m, url) => (url === '/peer/other/api/shelf/p1/file' ? {} : undefined));
  const c = card('p1');
  assert.deepEqual(c.querySelector('.shelfacts').children.map((b) => b.textContent), ['Copy', 'Review', 'Download']);
  const { createObjectURL, revokeObjectURL } = URL;
  Object.assign(URL, { createObjectURL: () => 'blob:1', revokeObjectURL: () => {} });
  const clicks = [];
  const realCreate = document.createElement;
  document.createElement = (t) => { const e = realCreate(t); if (t === 'a') e.click = () => clicks.push(e.download); return e; };
  button(c, 'Download').click();
  await tick(5);
  document.createElement = realCreate;
  Object.assign(URL, { createObjectURL, revokeObjectURL });
  assert.equal(asked('GET', /^\/peer\/other\/api\/shelf\/p1\/file$/).length, 1);
  assert.deepEqual(clicks, ['paper.pdf']);
});

test('in the phone app a file saves to Documents/Deck', async () => {
  await ready;
  const writes = [];
  window.Capacitor = { Plugins: { Filesystem: { writeFile: async (o) => { writes.push(o); } } } };
  globalThis.FileReader = class { readAsDataURL() { this.result = 'data:text/plain;base64,aGk='; this.onload(); } };
  assert.equal(await shelf.saveFile(new Blob(['hi']), 'notes.md'), 'Documents/Deck/notes.md');
  assert.deepEqual(writes, [{ path: 'Deck/notes.md', data: 'aGk=', directory: 'DOCUMENTS', recursive: true }]);
  delete window.Capacitor;
});

test('on a phone, a tap outside the open shelf or on a popup decides whether it shuts', async () => {
  await ready;
  window.localStorage.setItem('deck-pc', '0');
  el('#shelfhead').click();
  el('#shelfhead').click();
  assert.equal(el('#shelf').classList.contains('shut'), false);
  const menu = document.createElement('div');
  menu.id = 'tabmenu';
  document.body.append(menu);
  menu.click();
  assert.equal(el('#shelf').classList.contains('shut'), false);
  menu.remove();
  el('#boardcards').click();
  assert.equal(el('#shelf').classList.contains('shut'), true);
  window.localStorage.removeItem('deck-pc');
});

test('dragging a card into another makes a folder of the two; onto the chat attaches it', async () => {
  await ready;
  await showShelf([NOTE, CUT]);
  const into = card('c1');
  into.querySelector('summary').clientHeight = 20;
  drag(card('n1').querySelector('summary'), into.querySelector('summary'), { y: 10 });
  await tick(5);
  const arrange = asked('POST', /^\/api\/shelf-arrange$/).at(-1).body;
  const fid = arrange.folders[0].id;
  assert.deepEqual(arrange, { order: [{ id: fid }, { id: 'c1', folder: fid }, { id: 'n1', folder: fid }], folders: [{ id: fid, title: 'Folder' }] });

  await showShelf([NOTE, CUT]);
  card('n1').querySelector('summary').clientHeight = 20;
  drag(card('c1').querySelector('summary'), card('n1').querySelector('summary'), { y: 1 });
  await tick(5);
  assert.deepEqual(asked('POST', /^\/api\/shelf-arrange$/).at(-1).body, { order: [{ id: 'c1' }, { id: 'n1' }], folders: [] });

  S.attached = 'home/deck-1'; composer.useDraft('home/deck-1');
  el('#term').classList.add('chat');
  drag(card('n1').querySelector('summary'), el('#term'));
  assert.match(el('#attach').textContent, /A turn/);
  el('#term').classList.remove('chat');
  S.attached = null; composer.useDraft(null);
});

test('Deck files list the AGENTS notes and the skills, and open a note in the reader', async () => {
  await ready;
  answer = (m, url) => (url === '/api/skills' ? SKILLS : url.startsWith('/api/skills/file') ? { text: '# notes' } : undefined);
  el('#deckfiles summary').parentElement.open = true;
  el('#deckfiles details').dispatchEvent(new Ev('toggle', { bubbles: false }));
  await tick(10);
  const [agents, skills] = el('#deckfiles .deckarea').querySelectorAll(':scope > .dsub');
  assert.equal(agents.querySelector('.dcount').textContent, '2');
  assert.equal(agents.querySelector('.dpath').textContent, '~/infra');
  assert.deepEqual(agents.querySelectorAll('.dfile').map((b) => b.title), ['AGENTS.md', 'hosts/desk.md']);
  assert.equal(skills.querySelector('.dcount').textContent, '2');
  agents.querySelectorAll('.dfile')[1].click();
  await tick(10);
  assert.equal(S.pane.k, 'review');
  assert.ok(asked('GET', /^\/api\/skills\/file\?path=%40notes%2Fhosts%2Fdesk\.md$/).length > 0);
});

test('the Skills shelf filters, drags a skill into the chat, and disables one from its menu', async () => {
  await ready;
  answer = (m, url) => (url === '/api/skills' ? SKILLS : undefined);
  el('#skillshelfhead').click();
  await tick(10);
  assert.deepEqual(all('#skillshelflist .skitem').map((x) => x.dataset.skill), ['reports', 'zeta']);
  el('#skillshelfq').value = 'style';
  el('#skillshelfq').dispatchEvent(new Ev('input'));
  assert.deepEqual(all('#skillshelflist .skitem').map((x) => x.dataset.skill), ['reports']);
  assert.equal(all('#skillshelflist .skfile').length, 2);
  el('#skillshelfq').value = '';
  el('#skillshelfq').dispatchEvent(new Ev('input'));

  S.chatView = chat.mainPane.view = { name: 'home/deck-1' }; S.attached = 'home/deck-1'; composer.useDraft('home/deck-1');
  el('#term').classList.add('chat');
  drag(el('#skillshelflist .skrow'), el('#term'));
  assert.equal(el('#msg').value, '/reports ');

  el('#skillshelflist .skrow').dispatchEvent(new Ev('contextmenu', { clientX: 5, clientY: 5 }));
  assert.deepEqual(all('#tabmenu button').map((b) => b.textContent), ['Insert /reports into chat', 'Open & edit', 'Disable']);
  button(el('#tabmenu'), 'Disable').click();
  await tick(10);
  assert.deepEqual(window.fetches.filter((f) => f.method === 'PUT' && f.url === '/api/settings').at(-1).body, { disabled_skills: ['reports'] });
  assert.deepEqual(all('#skillshelflist .skitem').map((x) => x.dataset.skill), ['zeta', 'reports']);
  S.chatView = chat.mainPane.view = null; S.attached = null; composer.useDraft(null);
});

test('a removed Board card stays removed while a stale host still lists it, and comes back when restored', async () => {
  await ready;
  const card1 = { id: 'b1', kind: 'note', title: 'One', text: 'x', at: 1 };
  let list = [card1, { id: 'b2', kind: 'alert', title: 'Two', at: 2 }];
  answer = (m, url) => (url === '/api/board' && m === 'GET' ? structuredClone(list) : undefined);
  S.view = 'board';
  await shelf.loadBoard(true);
  assert.deepEqual(all('#boardcards .boardcard').map((c) => c.dataset.id), ['b2', 'b1']);
  assert.equal(el('#boardfilters [data-f="alert"]').textContent, 'Alerts 1');
  el('#boardcards [data-id="b1"] .boardx').click();
  assert.deepEqual(all('#boardcards .boardcard').map((c) => c.dataset.id), ['b2']);
  await tick(10);
  assert.equal(asked('DELETE', /^\/api\/board\/b1$/).length, 1);
  await shelf.loadBoard(true);
  assert.deepEqual(all('#boardcards .boardcard').map((c) => c.dataset.id), ['b2']);
  assert.equal(el('#boardtrashn').textContent, '1');

  list = [{ ...card1, deleted: 9 }, list[1]];
  el('#boardtrash').click();
  button(el('#boardbinlist'), 'Restore').click();
  assert.deepEqual(all('#boardcards .boardcard').map((c) => c.dataset.id), ['b2', 'b1']);
  await tick(10);
  assert.equal(asked('POST', /^\/api\/board\/b1\/restore$/).length, 1);
  el('#boardbin').close();
  S.view = 'term';
});

test('a new Board list card keeps its lines trimmed, without blank ones; a link sends its address', async () => {
  await ready;
  answer = () => undefined;
  el('#boardadd').click();
  el('#boardftype').querySelector('[data-k="list"]').click();
  assert.equal(el('#boardfurl').hidden, true);
  assert.equal(el('#boardftitle').placeholder, 'List name');
  el('#boardftitle').value = 'Groceries';
  el('#boardftext').value = ' milk \n\n eggs ';
  el('#boardform').dispatchEvent(new Ev('submit'));
  await tick(5);
  assert.deepEqual(asked('POST', /^\/api\/board$/).at(-1).body, { kind: 'list', title: 'Groceries', text: 'milk\neggs' });
  el('#boardadd').click();
  assert.equal(el('#boardftitle').placeholder, 'List name');
  el('#boardftype').querySelector('[data-k="link"]').click();
  el('#boardfurl').value = ' https://example.com ';
  el('#boardform').dispatchEvent(new Ev('submit'));
  await tick(5);
  assert.deepEqual(asked('POST', /^\/api\/board$/).at(-1).body, { kind: 'link', title: '', url: 'https://example.com' });
});
