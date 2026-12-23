const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const html = fs.readFileSync(path.join(__dirname, '../deck/static/index.html'), 'utf8');
const settings = fs.readFileSync(path.join(__dirname, '../deck/static/app/13-settings.js'), 'utf8');
const start = fs.readFileSync(path.join(__dirname, '../deck/static/app/14-start.js'), 'utf8');

test('Settings has a Logins section', () => {
  assert.match(html, /<section class="setsec" data-sec="logins"[^>]*>\s*<h3 class="setgroup">Logins<\/h3>[\s\S]*?<div id="setlogins"/);
});

test('Settings Logins renders one shared list without per-host loginhost headers', () => {
  const css = fs.readFileSync(path.join(__dirname, '../deck/static/style.css'), 'utf8');
  assert.ok(!settings.includes('loginhost'), '13-settings.js should not split logins with loginhost headers');
  assert.ok(!css.includes('.loginhost'), 'style.css should not define removed .loginhost style');
});

test('the setup asks for logins after choosing to host sessions, not for a client-only PC', () => {
  assert.match(html, /<dialog id="loginask">[\s\S]*?<div id="loginasklist"/);
  assert.match(start, /if \(!hosting\) \{[^}]*return; \}[\s\S]*?\$\("#loginask"\)\.showModal\(\);[\s\S]*?renderLogins\(\$\("#loginasklist"\), \{ fresh: true, only: HOME_HOST \}\)/);
});

test('Log in opens inline auth panel targeting the host that lacks it, with Switch account and fleet sync', () => {
  const core = fs.readFileSync(path.join(__dirname, '../deck/static/app/01-core.js'), 'utf8');
  assert.match(settings, /api\("POST", `\$\{hostBase\(target\)\}\/api\/logins\/\$\{t\.tool\}\/flow`, \{ switch: switching \}\)/);
  assert.match(settings, /openAuthPanel\(t, list, panel, \{ switching: true, target: list\.only \|\| HOME_HOST \}\)/);
  assert.match(settings, /"Switch account"/);
  assert.match(settings, /"Sync all hosts"/);
  assert.match(core, /const hostBase = \(host\) => \(!host \|\| host === HOME_HOST \? "" : `\/peer\/\$\{encodeURIComponent\(host\)\}`\);/);
});

test('Settings tabs: Appearance first and opened by default; each tab shows only its own sections (user 2026-11-08)', () => {
  const css = fs.readFileSync(path.join(__dirname, '../deck/static/style.css'), 'utf8');
  assert.match(html, /<div id="settabs" class="settabs" role="tablist">\s*<button[^>]*data-tab="look"[^>]*>Appearance<\/button>\s*<button[^>]*data-tab="general"[^>]*>General<\/button>/);
  assert.match(css, /#setform\[data-tab=general\] \.setsec:is\(\[data-sec=look\], \[data-sec=plugins\], \[data-sec=hosts\]\),\s*#setform\[data-tab=look\] \.setsec:not\(\[data-sec=look\]\),\s*#setform\[data-tab=plugins\] \.setsec:not\(\[data-sec=plugins\]\)/);
});

test('Hosts holds only multi-host settings; with one host it is greyed out and nothing is lost (user 2026-11-08)', () => {
  assert.match(html, /data-tab="hosts"[^>]*>Hosts<\/button>/);
  const from = html.indexOf('data-sec="hosts"'), hosts = html.slice(from, html.indexOf('</section>', from));
  for (const id of ['id="sethosts"', 'id="setorder"', 'name="appfailover"', 'id="sethostsone"'])
    assert.ok(hosts.includes(id), id);
  for (const id of ['name="hosting"', 'name="sessionagents"', 'id="devbtn"']) assert.ok(!hosts.includes(id), id);
  const look = html.slice(html.indexOf('data-sec="look"'), html.indexOf('</section>', html.indexOf('data-sec="look"')));
  assert.ok(look.includes('id="setaccent"'));
  const more = html.slice(html.indexOf('data-sec="more"'), html.indexOf('</section>', html.indexOf('data-sec="more"')));
  assert.ok(more.includes('id="devbtn"'));
});

test('mobile hides top bar bug button after base rule and exposes mobile top-bar tab toggles', () => {
  const css = fs.readFileSync(path.join(__dirname, '../deck/static/style.css'), 'utf8');
  const baseIdx = css.indexOf('.bugbtn { display: grid;');
  const hideIdx = css.indexOf(':where(html:not(.pc)) { .bugbtn { display: none; } }');
  assert.ok(baseIdx > 0 && hideIdx > baseIdx, 'mobile .bugbtn hide rule must come after base .bugbtn rule');
  assert.ok(html.includes('id="setmobiletabs"'));
  assert.ok(html.includes('id="setmobilebar"'));
  assert.ok(settings.includes('hidemobiletabs'));
  assert.ok(settings.includes('hidemobilebar'));
  assert.ok(css.includes('.tabbar button.mobhide, #msgbar button.mobhide { display: none !important; }'));
});
