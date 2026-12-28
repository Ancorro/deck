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
  assert.match(sel, /<option value="hex" data-mode="Streaming">Hex /);
  assert.match(html, /<form id="setform">\s*<section class="setsec" data-sec="voice"[^>]*>[^]*?id="sttmodels"/);
  assert.ok(html.indexOf('id="sttmodels"') < html.indexOf('data-sec="advanced"'));
  for (const m of opts) {
    if (m[1].startsWith('Hex ')) continue; // Hex chooses its own model.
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


for (const scenario of ['live', 'stop early', 'discard']) {
  test('opening audio during delayed Hex handshake: ' + scenario, async () => {
    const js = read('deck/static/app/09-composer.js');
    const sent = [];
    const node = () => ({ connect() {}, disconnect() {}, gain: {} });
    const ctx = {
      S: { prefs: { stt_model: 'hex' } }, sepBase: String, window: {},
      location: { protocol: 'https:', host: 'deck' },
      navigator: { mediaDevices: { getUserMedia: async () => ({ getTracks: () => [] }) } },
      setTimeout, clearTimeout,
      AudioContext: class {
        sampleRate = 16000;
        createMediaStreamSource = node;
        createScriptProcessor = node;
        createGain = node;
        close() {}
      },
      WebSocket: class {
        readyState = 0;
        constructor(url) { assert.equal(url, 'wss://deck/ws/transcribe?model=hex'); }
        send(frame) { sent.push(typeof frame === 'string' ? frame : new Int16Array(frame)[0]); }
        close() { this.readyState = 3; }
      },
    };
    const w = vm.runInNewContext(js.slice(js.indexOf('const MIC_AUDIO'), js.indexOf('function listen(w)')) +
      'newWebMic({ getSession: () => "a", msg: {value: ""}, mic: {classList: {add(){}, remove(){}, toggle(){}}} })', ctx);
    w.listening = true;
    await ctx.streamRecord(w);
    const sock = w.ws;
    const speak = n => w.proc.onaudioprocess({ inputBuffer: { getChannelData: () => [n] } });
    speak(0.25);
    speak(0.5);
    assert.deepEqual(sent, []);
    if (scenario !== 'live') ctx.stopWeb(w, scenario === 'discard');
    sock.readyState = 1;
    sock.onopen();
    if (scenario === 'live') { speak(1); ctx.stopWeb(w); }
    sock.onclose();
    const frames = scenario === 'live' ? [8192, 16384, 32767] : [8192, 16384];
    assert.deepEqual(sent, scenario === 'discard' ? [] : [...frames, '{"t":"end"}']);
  });
}

async function phoneMic(engine) {
  const js = read('deck/static/app/09-composer.js');
  const slice = (a, b) => js.slice(js.indexOf(a), js.indexOf(b, js.indexOf(a)));
  const noop = () => {}, identity = x => x, handlers = {}, events = {}, sent = [], messages = [];
  const classes = new Set(), mic = { classList: { add: c => classes.add(c), remove: c => classes.delete(c), toggle: noop } };
  const msgBox = { value: 'draft ', addEventListener: noop };
  const form = { addEventListener: (name, fn) => { handlers[name] = fn; }, classList: { toggle: noop } };
  const send = { addEventListener: noop };
  const node = () => ({ connect: noop, disconnect: noop, gain: {} });
  let socket, proc, attempt;
  const plugin = {
    addListener: (name, fn) => { events[name] = fn; }, modelStatus: async () => ({ ready: true }),
    start: async opts => { attempt = opts; }, stop: async () => {}, cancel: async () => {},
  };
  const ctx = {
    plugin, mic, msgBox, send, form, setTimeout, clearTimeout, window: {},
    $: sel => sel === '#say' ? form : send, S: { sessions: [], prefs: { stt_model: engine, transcribe: true } },
    COMPOSER_KEYS: ['main'], closePalette: noop, runCustomCommand: noop, withAttached: identity,
    withReader: identity, say: text => messages.push(text), recordSentMessage: noop,
    resetHistoryNav: noop, fitMsg: noop, draftFor: {}, renderAttached: noop, keepComposerDraft: noop,
    attachItemsOf: () => [], onHistoryInput: noop, readKey: noop, location: { protocol: 'https:', host: 'deck' },
    navigator: { mediaDevices: { getUserMedia: async () => ({ getTracks: () => [] }) } },
    AudioContext: class {
      sampleRate = 16000;
      createMediaStreamSource = node;
      createScriptProcessor() { return (proc = node()); }
      createGain = node;
      close() {}
    },
    WebSocket: class {
      readyState = 0;
      constructor() { socket = this; }
      send(frame) { sent.push(typeof frame === 'string' ? frame : new Int16Array(frame)[0]); }
      close() { this.readyState = 3; }
    },
  };
  vm.runInNewContext(slice('let touchSentAt', 'function submitMainBtw') +
    slice('const stopDictation =', 'for (const key of COMPOSER_KEYS) {') +
    'stopDictation.main = bindAppDictation({key:"main",mic,msg:msgBox,form,send,getSession:()=>"a"},plugin);', ctx);
  mic.onclick();
  await new Promise(resolve => setImmediate(resolve));
  return { mic, msgBox, sent, messages, events, classes, attempt,
    speak() { proc.onaudioprocess({ inputBuffer: { getChannelData: () => [0.25] } }); },
    submit() { form.onsubmit({ preventDefault: noop }); handlers.submit(); },
    open() { socket.readyState = 1; socket.onopen(); },
    transcript(text, final = false) { socket.onmessage({ data: JSON.stringify({ text, final }) }); },
    final() { socket.onmessage({ data: '{"text":"purple","final":true}' }); socket.onclose(); },
  };
}

for (const action of ['submit before open', 'submit after open', 'keep']) {
  test('Android Hex stop then ' + action, async () => {
    const d = await phoneMic('hex');
    d.speak();
    d.mic.onclick();
    if (action === 'submit before open') d.submit();
    d.open();
    if (action === 'submit after open') d.submit();
    d.final();
    assert.equal(d.msgBox.value, action === 'keep' ? 'draft purple' : '');
    assert.deepEqual(d.messages, action === 'keep' ? [] : ['draft ']);
    assert.deepEqual(d.sent, action === 'submit before open' ? [] : [8192, '{"t":"end"}']);
  });
}

for (const engine of ['parakeet-unified', 'system']) {
  test(engine + ' waits for native capture readiness and ignores stale signals', async () => {
    const d = await phoneMic(engine);
    assert.equal(d.classes.has('on'), false);
    d.events.ready({ captureId: 'old' });
    assert.equal(d.classes.has('on'), false);
    d.events.ready(d.attempt);
    assert.equal(d.classes.has('on'), true);
    d.events.end();
    assert.equal(d.classes.has('on'), false);
    d.mic.onclick();
    d.events.ready(d.attempt);
    assert.equal(d.classes.has('on'), false);
  });
}

test('streaming displays each full hypothesis after the draft and completed segments', async () => {
  const d = await phoneMic('hex');
  d.open();
  d.transcript('Purple elephants');
  assert.equal(d.msgBox.value, 'draft Purple elephants');
  d.transcript('Purple elephants walk.', true);
  d.transcript('Another');
  d.transcript('Another elephant follows');
  assert.equal(d.msgBox.value, 'draft Purple elephants walk. Another elephant follows');
  d.submit();
  d.final();
});
