const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const APP_DIR = path.join(__dirname, '../deck/static/app');
const files = fs.readdirSync(APP_DIR).filter((f) => f.endsWith('.js')).sort();
const sources = Object.fromEntries(files.map((f) => [f, fs.readFileSync(path.join(APP_DIR, f), 'utf8')]));

function stripCommentsAndStrings(src) {
  let out = '', i = 0;
  while (i < src.length) {
    const c = src[i];
    if (c === '/' && src[i + 1] === '/') {
      while (i < src.length && src[i] !== '\n') i++;
    } else if (c === '/' && src[i + 1] === '*') {
      i += 2;
      while (i + 1 < src.length && !(src[i] === '*' && src[i + 1] === '/')) i++;
      i += 2;
    } else if (c === '/' && /(?:^|[=(:,[!&|?;\n]|return\b)\s*$/.test(out)) {
      out += ' ';
      i++;
      let inClass = false;
      while (i < src.length && src[i] !== '\n') {
        if (src[i] === '\\') { i += 2; continue; }
        if (src[i] === '[') inClass = true;
        else if (src[i] === ']') inClass = false;
        else if (src[i] === '/' && !inClass) { i++; break; }
        i++;
      }
    } else if (c === '"' || c === "'" || c === '`') {
      out += ' ';
      i++;
      while (i < src.length && src[i] !== c) {
        if (src[i] === '\\') i += 2;
        else i++;
      }
      i++;
    } else {
      out += c;
      i++;
    }
  }
  return out;
}

function parseExports(src) {
  const names = new Set();
  for (const m of src.matchAll(/^export\s+\{([^}]*)\};?/gm)) {
    for (const part of m[1].split(',')) {
      const clean = part.trim().split(/\s+as\s+/).pop().trim();
      if (clean) names.add(clean);
    }
  }
  for (const m of src.matchAll(/^export\s+(?:async\s+)?function\s+([A-Za-z_$]\w*)/gm)) names.add(m[1]);
  for (const m of src.matchAll(/^export\s+(?:const|let|var)\s+([A-Za-z_$]\w*)/gm)) names.add(m[1]);
  return names;
}

function parseImports(src) {
  const specs = [];
  for (const m of src.matchAll(/^import\s+\{([\s\S]*?)\}\s+from\s+["'](\.[^"']+)["'];?/gm)) {
    const names = m[1].split(',').map((s) => s.trim().split(/\s+as\s+/)[0].trim()).filter(Boolean);
    specs.push({ from: m[2], names });
  }
  for (const m of src.matchAll(/^import\s+["'](\.[^"']+)["'];?/gm)) {
    specs.push({ from: m[1], names: [] });
  }
  return specs;
}

test('deck/static/app defines ES module package metadata', () => {
  const pkg = JSON.parse(fs.readFileSync(path.join(APP_DIR, 'package.json'), 'utf8'));
  assert.equal(pkg.type, 'module');
});

test('all ES module imports resolve, target exported symbols, and never reassign imported bindings', () => {
  const exportsByFile = Object.fromEntries(files.map((f) => [f, parseExports(sources[f])]));
  const edges = Object.fromEntries(files.map((f) => [f, []]));

  for (const f of files) {
    const imports = parseImports(sources[f]);
    const importedNames = new Set();
    for (const imp of imports) {
      assert.ok(imp.from.startsWith('./'), `${f}: expected ./ relative import, got ${imp.from}`);
      const target = imp.from.slice(2);
      assert.ok(files.includes(target), `${f}: missing import target ${target}`);
      edges[f].push(target);
      for (const name of imp.names) {
        assert.ok(exportsByFile[target].has(name), `${f}: ${target} does not export ${name}`);
        importedNames.add(name);
      }
    }

    const clean = stripCommentsAndStrings(sources[f])
      .replace(/^import\s+[\s\S]*?;\s*$/gm, '')
      .replace(/^export\s+\{[^}]*\};?\s*$/gm, '');
    for (const sym of importedNames) {
      const assignRe = new RegExp(`(?<![.\\w$])${sym}\\s*(?:=(?!=)|\\+=|-=|\\+\\+|--)`, 'g');
      assert.equal(assignRe.test(clean), false, `${f}: must not reassign imported binding ${sym}`);
    }
    const banned = clean.match(/(?<![.\w$])(?:picking|setPicking)(?![.\w$:])/);
    assert.equal(banned, null, `${f}: removed global ${banned?.[0]} must not be referenced`);
  }

  // Calls to sibling-exported identifiers must import (or locally declare/export) that binding.
  const allExports = new Set(Object.values(exportsByFile).flatMap((s) => [...s]));
  for (const f of files) {
    const clean = stripCommentsAndStrings(sources[f])
      .replace(/^import\s+[\s\S]*?;\s*$/gm, '')
      .replace(/^export\s+\{[^}]*\};?\s*$/gm, '');
    const declared = new Set([...parseExports(sources[f])]);
    for (const imp of parseImports(sources[f])) imp.names.forEach((n) => declared.add(n));
    for (const m of clean.matchAll(/(?:function\s*\*?|class)\s+([A-Za-z_$]\w*)/g)) declared.add(m[1]);
    for (const m of clean.matchAll(/\b(?:const|let|var)\s+([A-Za-z_$]\w*)/g)) declared.add(m[1]);
    for (const m of clean.matchAll(/\bcatch\s*\(\s*([A-Za-z_$]\w*)\s*\)/g)) declared.add(m[1]);
    for (const m of clean.matchAll(/(?:function(?:\s+[A-Za-z_$]\w*)?\s*|(?<!\w))\(([^()]*)\)\s*(?:=>|\{)/g)) {
      for (const p of m[1].split(',')) {
        const name = p.trim().replace(/^\.\.\./, '').split(/[=:]/)[0].trim();
        if (/^[A-Za-z_$]\w*$/.test(name)) declared.add(name);
      }
    }
    for (const m of clean.matchAll(/(?<![.\w$\\])([A-Za-z_$]\w*)\s*\(/g)) {
      const sym = m[1];
      if (allExports.has(sym) && !declared.has(sym)) {
        assert.fail(`${f}: calls sibling export ${sym}() without importing it`);
      }
    }
  }

  // Every module in deck/static/app/*.js is reachable from 14-start.js.
  const seen = new Set(['14-start.js']);
  const queue = ['14-start.js'];
  while (queue.length) {
    const cur = queue.shift();
    for (const nxt of edges[cur]) {
      if (!seen.has(nxt)) { seen.add(nxt); queue.push(nxt); }
    }
  }
  assert.deepEqual([...seen].sort(), files);
});
