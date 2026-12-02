const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

// The reader refreshes agents' edits (user 2026-11-08: "add a refresh button ... or auto refresh, even better").
const html = fs.readFileSync(path.join(__dirname, '../deck/static/index.html'), 'utf8');
const review = fs.readFileSync(path.join(__dirname, '../deck/static/app/11-review.js'), 'utf8');

test('the reader has a refresh button that reloads the open document fresh', () => {
  assert.match(html, /<button type="button" id="docreload"[^>]*>↻<\/button>/);
  assert.match(review, /\$\("#docreload"\)\.onclick = \(\) => \{ if \(reviewDoc\) openDoc\(reviewDoc, true\); \};/);
  assert.match(review, /async function openDoc\(id, fresh = false\)/);
});

test('a shelf text document and a skill file are watched, not only linked files', () => {
  assert.match(review, /const docVersion = \(it\) => it\.skill/);
  assert.match(review, /api\("GET", `\/api\/skills\/stat/);
  assert.match(review, /\/api\/shelf\/\$\{it\.id\}\/mtime`\)\.then\(\(m\) => `\$\{m\.mtime\}:\$\{m\.size\}`\)/);
  assert.match(review, /if \(!it\.file\?\.linked && \(it\.kind !== "doc" \|\| \(it\.file && !it\.file\.type\.startsWith\("text\/"\)\)\)\) return;/);
  assert.match(review, /if \(document\.hidden \|\| linkBusy\) return;/);
});
