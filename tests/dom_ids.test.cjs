const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const root = path.join(__dirname, '..');
const html = fs.readFileSync(path.join(root, 'deck/static/index.html'), 'utf8')
  .replace(/<!--[\s\S]*?-->/g, '').replace(/<script\b[^>]*>[\s\S]*?<\/script>/g, '');
const SVG = new Set(['svg', 'symbol', 'use', 'path', 'g']);
const ids = [...html.matchAll(/<([a-z][\w-]*)\b[^>]*?\sid="([^"]+)"/g)].filter((m) => !SVG.has(m[1]));
const want = `type DeckIds = {\n${ids.map((m) => `  "#${m[2]}": "${m[1]}";\n`).join('')}};\n`;
const file = path.join(root, 'deck/static/dom.d.ts');
if (process.argv.includes('--write')) fs.writeFileSync(file, want);

test('dom.d.ts lists every id in index.html with its tag, once', () => {
  assert.equal(new Set(ids.map((m) => m[2])).size, ids.length, 'an id appears twice in index.html');
  assert.equal(fs.readFileSync(file, 'utf8'), want, 'stale: run node tests/dom_ids.test.cjs --write');
});
