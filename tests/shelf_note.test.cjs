const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

// + Note and editing text documents (user 2026-12-11: "Let me add item to the shelf, Right now it does not open a text
// editor"; "Add regression tests for features added").
const html = fs.readFileSync(path.join(__dirname, '../deck/static/index.html'), 'utf8');
const shelf = fs.readFileSync(path.join(__dirname, '../deck/static/app/10-shelf.js'), 'utf8');
const review = fs.readFileSync(path.join(__dirname, '../deck/static/app/11-review.js'), 'utf8');

test('the shelf has a + Note button that makes an empty Markdown note and opens it to write in', () => {
  assert.match(html, /<button type="button" id="shelfnote"[^>]*>\+ Note<\/button>/);
  assert.match(shelf, /\$\("#shelfnote"\)\.onclick = /);
  assert.match(shelf, /api\("POST", "\/api\/shelf", \{ kind: "doc", text: "", title: noteTitle\(\) \}\)/);
  assert.match(shelf, /`Note \$\{d\.getFullYear\(\)\}[^`]*\.md`/);
  // wide screen: the reader's editor; phone: the full screen editor
  assert.match(shelf, /if \(wide\.matches\) \{ setReview\(true\); show\("term"\); return editDoc\(it\.id\); \}\n  return writeFull\(it\);/);
});

// The reader's openDoc, isTextDoc and editDoc, run with a fake page
function isTextDoc() {
  const start = review.indexOf('const isTextDoc =');
  return new Function(`${review.slice(start, review.indexOf('\n', start))}; return isTextDoc;`)();
}

test('notes and text files are editable; PDFs, Word files, saved turns and links are not', () => {
  const t = isTextDoc();
  assert.equal(t({ kind: 'doc', text: '' }), true);
  assert.equal(t({ kind: 'doc', file: { type: 'text/markdown' } }), true);
  assert.equal(t({ kind: 'doc', file: { type: 'text/plain' } }), true);
  assert.equal(t({ kind: 'doc', file: { type: 'application/pdf' } }), false);
  assert.equal(t({ kind: 'doc', file: { type: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document' } }), false);
  assert.equal(t({ kind: 'turn', text: 'hi' }), false);
  assert.equal(t({ kind: 'link', url: 'https://example.com' }), false);
  assert.equal(t({ kind: 'doc', skill: 'x/SKILL.md' }), false);  // skills save through their own route
});

test('the reader shows Edit for text documents and saves them to the shelf on the host that keeps the file', () => {
  assert.match(review, /const isEditable = \(it\) => Boolean\(it\?\.skill \|\| isTextDoc\(it\)\);/);
  assert.match(review, /editBtn\.hidden = !editable;/);
  assert.doesNotMatch(review, /editBtn\.hidden = !it\.skill/);
  assert.match(review, /if \(it\.skill\) \{[\s\S]*?api\("PUT", "\/api\/skills\/file", \{ path: it\.skill, text: ta\.value \}\);[\s\S]*?\} else \{[\s\S]*?await saveDocText\(it, ta\.value\);[\s\S]*?\}/);
  assert.match(review, /const saveDocText = \(it, text\) => api\("PUT", `\$\{hostBase\(it\.file\?\.host\)\}\/api\/shelf\/\$\{it\.id\}\/text`, \{ text \}\);/);
  // + Note opens with the editor already open
  assert.match(review, /function editDoc\(id\) \{\n  editNext = id;\n  return openDoc\(id\);/);
  assert.match(review, /if \(editNext === it\.id\) \{ editNext = ""; enterEdit\(it\); \}/);
});

test('the phone editor saves through the same route and asks before dropping unsaved text', () => {
  const start = shelf.indexOf('function writeFull(it)');
  const body = shelf.slice(start, shelf.indexOf('\n}\n', start));
  assert.match(body, /await saveDocText\(it, ta\.value\)/);
  assert.match(body, /if \(ta\.value !== saved && !confirmTwice\(close, "Discard\?"\)\) return;/);
  assert.match(body, /e\.key\.toLowerCase\(\) [!=]== "s"/);
  assert.match(shelf, /const edit = isTextDoc\(it\) \? h\("button"/);
});
