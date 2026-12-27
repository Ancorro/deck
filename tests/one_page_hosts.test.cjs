const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const part = (name) => fs.readFileSync(path.join(__dirname, `../deck/static/app/${name}.js`), 'utf8');
const source = part('13-settings') + part('04-pad');

test("Settings lists no hosts, and the name is the whole Deck's", () => {
  const html = fs.readFileSync(path.join(__dirname, '../deck/static/index.html'), 'utf8');
  assert.doesNotMatch(html, /id="hostlist"/);
  assert.match(html, /<h3 class="setgroup">Deck<\/h3>[\s\S]{0,200}<label class="setrow stack">Name <small[^>]*>[^<]*<\/small><input id="setalias" name="alias"/);
  const settings = fs.readFileSync(path.join(__dirname, '../deck/core/settings.py'), 'utf8');
  assert.doesNotMatch(settings.match(/^PER_HOST = .*$/m)[0], /"alias"/);
});

test('Build on another host goes through the peer proxy, never to its site', () => {
  assert.match(part('01-core'), /const hostBase = \(host\) => \(!host \|\| host === HOME_HOST \? "" : `\/peer\/\$\{encodeURIComponent\(host\)\}`\);/);
  assert.match(source, /api\("POST", `\$\{hostBase\(at\)\}\/api\/build`/);
  assert.doesNotMatch(source, /location\.href = `\$\{target\.dataset\.url\}/);
});

test('Settings → Hosts → Names and colours: every host a name and colour wheel, shared; the header LED opens nothing of its own', () => {
  const html = fs.readFileSync(path.join(__dirname, '../deck/static/index.html'), 'utf8');
  assert.match(html, /<label class="setrow stack">Name <small[^>]*>[^<]*<\/small><input id="setalias"/);
  assert.match(html, /<div id="sethosts" class="sethosts"><\/div>/);
  assert.doesNotMatch(html, /id="ledbtn"|id="ledpick"|id="setled"/);
  assert.match(source, /saveSetting\(\{ hostnames: \{ \[name\]: \{ alias, led: hexColor\(colour\) \} \} \}\)/);
  const chips = part('05-tabs');
  assert.match(chips, /h\("span", \{ class: "chname" \}, x\?\.aka \|\| host\)/);
});

test('Settings groups: Deck, Hosts, Logins, New sessions, Chat, Appearance, Projects, Plugins, More, Advanced', () => {
  const html = fs.readFileSync(path.join(__dirname, '../deck/static/index.html'), 'utf8');
  const from = html.indexOf('<form id="setform">'), form = html.slice(from, html.indexOf('</form>', from));
  assert.deepEqual([...form.matchAll(/<(?:h3|summary) class="setgroup">([^<]+)</g)].map((m) => m[1]),
    ['Deck', 'Hosts', 'Logins', 'New sessions', 'Chat', 'Appearance', 'Projects', 'Plugins', 'More', 'Advanced']);
});

test("in the phone app, Back on a host's page closes a dialog, else leaves the app; Settings can pair with another Deck", () => {
  const main = fs.readFileSync(path.join(__dirname, '../app/native/MainActivity.java'), 'utf8');
  assert.match(main, /if \(url == null \|\| url\.startsWith\("https:\/\/localhost"\)\)/);
  assert.match(main, /if \(!"1"\.equals\(closed\)\) moveTaskToBack\(true\);/);
  const html = fs.readFileSync(path.join(__dirname, '../deck/static/index.html'), 'utf8');
  assert.match(html, /<button type="button" id="hostsbtn" hidden class="setrow link">Pair with another Deck /);
  assert.match(source, /\$\("#hostsbtn"\)\.onclick = \(\) => \{ location\.href = "https:\/\/localhost\/#pair"; \};/);
  const app = fs.readFileSync(path.join(__dirname, '../app/www/index.html'), 'utf8');
  assert.match(app, /if \(location\.hash === "#pair" \|\| location\.hash === "#hosts"\)/);
  assert.doesNotMatch(html, /id="sitenote"/);
});

test('a page shows the saved theme and Deck name before the server answers (no light flash or "…" over iroh)', () => {
  const html = fs.readFileSync(path.join(__dirname, '../deck/static/index.html'), 'utf8');
  const head = html.slice(0, html.indexOf('</head>'));
  assert.match(head, /document\.documentElement\.dataset\.theme = /);
});

test("on a PC, a click on the tab column's empty space does not shut it", () => {
  const pad = part('04-pad');
  assert.match(pad, /\$\("#padcol"\)\.addEventListener\("click", \(e\) => \{\n  if \(wide\.matches\) return;/);
});

test('App in the phone app asks for a browser link instead of downloading in the WebView', () => {
  const html = fs.readFileSync(path.join(__dirname, '../deck/static/index.html'), 'utf8');
  assert.match(html, /<button type="button" id="appbtn" hidden class="setrow link">App /);
  assert.match(html, /<dialog id="applink">/);
  assert.match(source, /\$\("#appbtn"\)\.hidden = !window\.Capacitor;/);
  assert.match(source, /api\("POST", "\/api\/app\/link"\)/);
  const java = fs.readFileSync(path.join(__dirname, '../app/native/MainActivity.java'), 'utf8');
  assert.match(java, /setDownloadListener/);
  assert.match(java, /CATEGORY_APP_BROWSER/);
});

test('the reader has a Download button (user: "I need to be able to download the PDFs from the shelf")', () => {
  const html = fs.readFileSync(path.join(__dirname, '../deck/static/index.html'), 'utf8');
  assert.match(html, /id="docdl" class="ghost small" hidden/);
});
