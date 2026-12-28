const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const src = fs.readFileSync(path.join(__dirname, '../app/native/DictationPlugin.java'), 'utf8');
const body = (sig) => {
  const i = src.indexOf(sig);
  assert.ok(i >= 0, `missing ${sig}`);
  let depth = 0;
  for (let j = src.indexOf('{', i); j < src.length; j++) {
    if (src[j] === '{') depth++;
    else if (src[j] === '}' && --depth === 0) return src.slice(i, j + 1);
  }
  throw new Error(`unbalanced ${sig}`);
};

test('on-device recording thread never touches fields that stopSherpa clears', () => {
  const start = body('private void startSherpa(');
  const thread = start.slice(start.indexOf('new Thread('), start.indexOf('"deck-stt-rec"'));
  assert.ok(thread.length > 0, 'record thread not found');
  assert.doesNotMatch(thread, /\baudioRecord\b|\bpcmBuf\b/, 'thread must use local copies, not the nulled fields');
  assert.match(thread, /catch \(Throwable/, 'record thread must not let an exception kill the app');
});

test('stopSherpa joins the reader before releasing the recorder and catches native errors', () => {
  const stop = body('private void stopSherpa(');
  assert.ok(stop.indexOf('rt.join') < stop.indexOf('ar.release()'), 'release AudioRecord only after the reader exits');
  assert.match(stop, /catch \(Throwable e\)/, 'model load errors (UnsatisfiedLinkError, OutOfMemoryError) must become error events');
});

test('download and destroy cannot crash the app', () => {
  assert.match(body('public void downloadModel('), /catch \(Throwable e\)/);
  const destroy = body('protected void handleOnDestroy(');
  assert.doesNotMatch(destroy.replace(/sttExec\.execute\([\s\S]*?\}\);/, ''), /sherpaRec\.release\(\)/,
    'release the recognizer on the decode thread, never while a decode may be running');
  assert.doesNotMatch(destroy, /shutdownNow\(\)/, 'shutdownNow would interrupt a decode and skip the queued release');
});

test('voice corrections are literal, longest first, scoped and non-recursive', () => {
  const js = fs.readFileSync(path.join(__dirname, '../deck/static/app/09-composer.js'), 'utf8');
  const correct = require('node:vm').runInNewContext(js.slice(js.indexOf('function correctDictation('),
    js.indexOf('function voiceText(')) + '\ncorrectDictation');
  const rules = 'flow => drift\nflow spec => FlowSpec\ndrift => X\nc++ => $&\ninvalid';
  assert.equal(correct('FLOW spec, flow, overflow, c++!', '', rules), 'FlowSpec, drift, overflow, $&!');
  assert.equal(correct('Research atlas.', 'research-atlas', ''), 'research-atlas.');
  assert.equal(correct('Research atlas.', 'deck', ''), 'Research atlas.');
  assert.equal(correct('research atlas', 'research-atlas', 'research atlas => Atlas'), 'Atlas');
});

test('native ready is emitted on first captured samples or current system readiness', () => {
  const local = body('private void startSherpa(');
  assert.match(local, /ar\.startRecording\(\)[\s\S]*ar\.read\([\s\S]*if \(n > 0\)[\s\S]*if \(first && recording\.get\(\)\)[\s\S]*first = false;\s*captureReady\(captureId\)/);
  assert.equal(local.match(/captureReady\(/g).length, 1);
  assert.match(body('public void onReadyForSpeech('), /if \(current\(\)\) captureReady\(captureId\)/);
  assert.match(body('private void micPermission('), /pendingPermission != call[\s\S]*return;[\s\S]*begin\(call/);
  for (const method of ['stop', 'cancel']) assert.match(body('public void ' + method + '('), /pendingPermission = null/);
});
