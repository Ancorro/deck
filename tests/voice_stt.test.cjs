const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const root = path.join(__dirname, '..');
const read = (p) => fs.readFileSync(path.join(root, p), 'utf8');

test('09-composer.js connects directly to /ws/transcribe with ?model= and never passes /ws/transcribe to wsPath()', () => {
  const js = read('deck/static/app/09-composer.js');
  assert.doesNotMatch(js, /wsPath\(\s*["']\/ws\/transcribe/, 'wsPath is for session names, not raw /ws/transcribe');
  assert.match(js, /new WebSocket\(`\$\{proto\}:\/\/\$\{location\.host\}\/ws\/transcribe\$\{sttModelQs\(\)\}`\)/);
  assert.match(js, /fetch\(`\/api\/transcribe\$\{sttModelQs\(\)\}`/);
  assert.match(js, /new AC\(\{ sampleRate: 16000 \}\)/);
});

test('index.html voice model options clearly display model size and streaming type', () => {
  const html = read('deck/static/index.html');
  const sel = html.slice(html.indexOf('<select name="stt_model"'), html.indexOf('</select>', html.indexOf('<select name="stt_model"')));
  const opts = [...sel.matchAll(/<option [^>]*>([^<]+)<\/option>/g)];
  assert.ok(opts.length >= 6);
  for (const m of opts) {
    assert.match(m[1], /\[\d+(?:\.\d+)?[MB]\s*·\s*(?:Streaming|Not streaming)/, `option missing size/type: ${m[1]}`);
  }
});

test('deck/api/app.py registers transcribe before terminal so /ws/transcribe is not shadowed by /ws/{name}', () => {
  const py = read('deck/api/app.py');
  const m = py.match(/ROUTE_MODULES\s*=\s*\(([^)]+)\)/);
  assert.ok(m, 'ROUTE_MODULES tuple found');
  const mods = m[1].split(',').map((s) => s.trim());
  assert.ok(mods.indexOf('transcribe') >= 0 && mods.indexOf('terminal') >= 0);
  assert.ok(mods.indexOf('transcribe') < mods.indexOf('terminal'), 'transcribe must precede terminal');
});

test('phone app does not silently auto-download the voice model on load and Settings surfaces download errors', () => {
  const composer = read('deck/static/app/09-composer.js');
  const settings = read('deck/static/app/13-settings.js');
  assert.doesNotMatch(composer, /ensureAppVoiceModel|downloadModel\(/);
  assert.match(settings, /plug\.downloadModel\(\{ baseUrl: `\$\{location\.origin\}\/api\/transcribe\/model-file\/` \}\)/);
  assert.match(settings, /toast\(errText\(e\)\)/);
});

