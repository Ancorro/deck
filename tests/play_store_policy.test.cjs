const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { setupDom, load, tick } = require('./frontend_dom.cjs');

let answer = () => undefined;
const { document, window } = setupDom({
  fetch: (m, url, body) => answer(m, url, body),
});

const ready = (async () => {
  await load('app/01-core.js');
  await load('app/14-start.js');
})();

const el = (sel) => document.querySelector(sel);

test('non-Capacitor browser keeps #appbtn hidden', async () => {
  await ready;
  delete window.Capacitor;
  await load('app/13-settings.js?case=browser');
  await tick(10);
  assert.equal(el('#appbtn').hidden, true);
});

test('Play Store build (Hosts.info -> { playStore: true }) never unhides #appbtn', async () => {
  await ready;
  let resolveInfo;
  window.Capacitor = {
    Plugins: {
      Hosts: {
        info: () => new Promise((r) => { resolveInfo = r; }),
      },
    },
  };
  await load('app/13-settings.js?case=playstore');
  assert.equal(el('#appbtn').hidden, true, 'hidden before Hosts.info resolves');
  resolveInfo({ playStore: true });
  await tick(10);
  assert.equal(el('#appbtn').hidden, true, 'stays hidden when playStore is true');
  delete window.Capacitor;
});

test('sideloaded build (Hosts.info -> { playStore: false }) shows #appbtn and fetches /api/app/link on click', async () => {
  await ready;
  window.Capacitor = {
    Plugins: {
      Hosts: {
        info: async () => ({ playStore: false }),
      },
    },
  };
  await load('app/13-settings.js?case=sideload');
  await tick(10);
  assert.equal(el('#appbtn').hidden, false);

  answer = (m, url) => (m === 'POST' && url === '/api/app/link' ? { url: 'https://host.ts.net/static/deck.apk?t=1' } : undefined);
  el('#appbtn').click();
  await tick(10);
  assert.equal(el('#applink').open, true);
  assert.equal(el('#applinkurl').value, 'https://host.ts.net/static/deck.apk?t=1');
  assert.equal(el('#applinkopen').href, 'https://host.ts.net/static/deck.apk?t=1');
  el('#applink').close();
  answer = () => undefined;
  delete window.Capacitor;
});

test('older Capacitor build without Hosts.info still shows #appbtn', async () => {
  await ready;
  window.Capacitor = { Plugins: {} };
  await load('app/13-settings.js?case=missing-info');
  await tick(10);
  assert.equal(el('#appbtn').hidden, false);
  delete window.Capacitor;
});

test('Hosts.info rejecting or throwing synchronously falls back to showing #appbtn', async () => {
  await ready;
  window.Capacitor = {
    Plugins: {
      Hosts: {
        info: async () => { throw new Error('unimplemented'); },
      },
    },
  };
  await load('app/13-settings.js?case=reject-info');
  await tick(10);
  assert.equal(el('#appbtn').hidden, false);

  window.Capacitor = {
    Plugins: {
      Hosts: {
        info: () => { throw new Error('sync error'); },
      },
    },
  };
  await load('app/13-settings.js?case=throw-info');
  await tick(10);
  assert.equal(el('#appbtn').hidden, false);
  delete window.Capacitor;
});

test('Android native code enforces Play Store APK download block and exposes Hosts.info', () => {
  const main = fs.readFileSync(path.join(__dirname, '../app/native/MainActivity.java'), 'utf8');
  assert.match(main, /boolean\s+isPlayStoreInstall\(\)/);
  assert.match(main, /"com\.android\.vending"\.equals\(installer\)/);
  assert.match(main, /Build\.VERSION\.SDK_INT\s*>=\s*Build\.VERSION_CODES\.R/);
  assert.match(main, /getInstallSourceInfo\(getPackageName\(\)\)\.getInstallingPackageName\(\)/);
  assert.match(main, /getInstallerPackageName\(getPackageName\(\)\)/);
  assert.match(main, /setDownloadListener\([\s\S]*\.apk[\s\S]*isPlayStoreInstall\(\)[\s\S]*CATEGORY_APP_BROWSER/);

  const plugin = fs.readFileSync(path.join(__dirname, '../app/native/HostsPlugin.java'), 'utf8');
  assert.match(plugin, /@PluginMethod\s+public\s+void\s+info\(PluginCall\s+call\)/);
  assert.match(plugin, /res\.put\("playStore",\s*[\s\S]*isPlayStoreInstall\(\)\)/);
});
