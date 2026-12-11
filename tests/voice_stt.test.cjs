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

test('13-settings.js applySttModelOptions defers replacement while select is focused and preserves current value', () => {
  const js = read('deck/static/app/13-settings.js');
  const start = js.indexOf('let pendingSttOptions = null;');
  const end = js.indexOf('let savedTimer;');
  const listeners = {};
  const list = {
    value: 'parakeet-v2',
    options: [
      { value: 'auto', textContent: 'Auto', dataset: {} },
      { value: 'parakeet-v2', textContent: 'Parakeet v2', dataset: {} },
    ],
    replaced: 0,
    replaceChildren(...els) {
      this.replaced += 1;
      this.options = els;
    },
    addEventListener(ev, fn) { listeners[ev] = fn; },
  };
  const hint = { textContent: '' };
  const ctx = {
    S: { prefs: { stt_model: 'parakeet-v2' } },
    document: { activeElement: list },
    $: (s) => (s === '#sttmodels' ? list : s === '#stthint' ? hint : null),
    h: (_tag, attrs, text) => ({
      value: attrs.value,
      textContent: text,
      dataset: {
        ...(attrs['data-size'] ? { size: attrs['data-size'] } : {}),
        ...(attrs['data-mode'] ? { mode: attrs['data-mode'] } : {}),
      },
    }),
  };
  vm.createContext(ctx);
  vm.runInContext(`${js.slice(start, end)}\nthis.applySttModelOptions = applySttModelOptions;`, ctx);

  const items = [
    { id: 'auto', label: 'Auto — parakeet-v2 [0.6B · Not streaming · GPU]', size: '0.6B', mode: 'Not streaming' },
    { id: 'parakeet-v2', label: 'Parakeet TDT v2 [0.6B · Not streaming] — English, GPU FP32', size: '0.6B', mode: 'Not streaming' },
    { id: 'whisper-turbo', label: 'Whisper Large v3 Turbo [809M · Not streaming] — English, GPU FP16', size: '809M', mode: 'Not streaming' },
  ];

  // Focused: must not clobber open dropdown
  ctx.applySttModelOptions(list, items);
  assert.equal(list.replaced, 0, 'must not replaceChildren while #sttmodels is focused');

  // User changes selection before blur, then blurs -> updates options and keeps new value + hint
  ctx.S.prefs.stt_model = 'whisper-turbo';
  ctx.document.activeElement = null;
  listeners.blur();
  assert.equal(list.replaced, 1);
  assert.equal(list.value, 'whisper-turbo');
  assert.match(hint.textContent, /Size: 809M · Type: Not streaming/);

  // Identical list: no-op replaceChildren
  ctx.applySttModelOptions(list, items);
  assert.equal(list.replaced, 1, 'identical options must not trigger replaceChildren');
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

test('deck/api/__init__.py registers host before terminal so /ws/transcribe is not shadowed by /ws/{name}', () => {
  const py = read('deck/api/__init__.py');
  const m = py.match(/ROUTE_MODULES\s*=\s*\(([^)]+)\)/);
  assert.ok(m, 'ROUTE_MODULES tuple found');
  const mods = m[1].split(',').map((s) => s.trim());
  assert.ok(mods.indexOf('host') >= 0 && mods.indexOf('terminal') >= 0);
  assert.ok(mods.indexOf('host') < mods.indexOf('terminal'), 'host must precede terminal');
});

test('13-settings.js saveSetting retries once on transient 503 retry response', () => {
  const js = read('deck/static/app/13-settings.js');
  const fn = js.slice(js.indexOf('async function saveSetting('), js.indexOf('\n}\n', js.indexOf('async function saveSetting(')));
  assert.match(fn, /if \(err\?\.retry \|\| err\?\.status === 503\)/);
  const core = read('deck/static/app/01-core.js');
  assert.match(core, /if \(data\.retry\) err\.retry = true;/);
});
