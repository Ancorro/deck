const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const root = path.resolve(__dirname, "..");
const html = fs.readFileSync(path.join(root, "deck/static/index.html"), "utf8");
const tabsJs = fs.readFileSync(path.join(root, "deck/static/app/05-tabs.js"), "utf8");
const composerJs = fs.readFileSync(path.join(root, "deck/static/app/09-composer.js"), "utf8");
const padJs = fs.readFileSync(path.join(root, "deck/static/app/04-pad.js"), "utf8");
const chatJs = fs.readFileSync(path.join(root, "deck/static/app/07-chat.js"), "utf8");

test("closed-chats trash uses modal dialog instead of inline details drawer", () => {
  assert.doesNotMatch(html, /<details id="tabtrash"/);
  assert.match(html, /<button type="button" id="tabtrashbtn"/);
  assert.match(html, /<dialog id="tabtrashdlg" class="trashdlg">/);
  assert.match(html, /id="tabtrashq"/);
  assert.match(html, /id="tabtrashhosts"/);
  assert.match(html, /id="tabtrashempty"/);
  assert.match(tabsJs, /function renderTabTrash\(\)/);
  assert.match(tabsJs, /\/api\/session-trash`?\)/);
});

test("Chat composer menus and Scripts pad buttons cache in localStorage", () => {
  assert.match(composerJs, /const MENU_CACHE_KEY = "deck-menu-cache"/);
  assert.match(composerJs, /getCachedMenu\(cacheKey\)/);
  assert.match(composerJs, /saveCachedMenu\(S\.menuReq\.cacheKey/);
  assert.match(composerJs, /pendingMenuPicks\.set\(/);
  assert.match(chatJs, /menu\(_v, ev\) \{ fillMenu\(ev\); \}/);
  assert.match(padJs, /const BUTTONS_CACHE_KEY = "deck-buttons-cache"/);
  assert.match(padJs, /S\.buttons = readJson\(BUTTONS_CACHE_KEY,/);
  assert.match(padJs, /writeJson\(BUTTONS_CACHE_KEY, fresh\)/);
});

test("consecutive thinking blocks collapse repeated Thinking tags", () => {
  const css = fs.readFileSync(path.join(root, "deck/static/style.css"), "utf8");
  assert.match(chatJs, /function mergeConsecutiveThinks\(blocks\)/);
  assert.match(chatJs, /mergeConsecutiveThinks\(ev\.blocks\)\.map\(\(b\) => chatBlock\(v, b\)\)/);
  assert.match(css, /\.cthink \+ \.cthink > \.cthinkhd/);
  assert.match(css, /\.cmsg:has\(> \.cthink:last-child\) \+ \.cmsg > \.cthink:first-child > \.cthinkhd \{ display: none; \}/);
});

test("Chat composer provides / slash command and skill autocomplete palette", () => {
  assert.match(html, /id="slashmenu"/);
  assert.match(composerJs, /const SLASH_COMMANDS = \[/);
  assert.match(composerJs, /api\("GET", "\/api\/skills\?all=1"\)/);
  assert.match(composerJs, /function updateSlash\(\)/);
  assert.match(composerJs, /function applySlashItem\(/);
});

test("Markdown renders Mermaid and LaTeX fenced blocks with pinned SRI and Source toggle", () => {
  const mdJs = fs.readFileSync(path.join(root, "deck/static/app/08-markdown.js"), "utf8");
  const prefsJs = fs.readFileSync(path.join(root, "deck/static/app/02-prefs.js"), "utf8");
  assert.match(mdJs, /const MERMAID_URL = "https:\/\/cdn\.jsdelivr\.net\/npm\/mermaid@\d+\.\d+\.\d+\/dist\/mermaid\.min\.js"/);
  assert.match(mdJs, /const MERMAID_SRI = "sha384-[A-Za-z0-9+/=]{64}"/);
  assert.match(mdJs, /securityLevel: "strict"/);
  assert.match(mdJs, /class="ccode cmermaid"/);
  assert.match(mdJs, /class="ccode clatex"/);
  assert.match(mdJs, /\\\\begin\\\{\(\?:equation\|align\|alignat\|gather\|multline\)/);
  assert.match(prefsJs, /rethemeMermaid\(\)/);
});

test("Plugins dropdown discovers and proxies UI plugins across peer hosts", () => {
  const plugJs = fs.readFileSync(path.join(root, "deck/static/app/13-plugins.js"), "utf8");
  const setJs = fs.readFileSync(path.join(root, "deck/static/app/13-settings.js"), "utf8");
  const peersPy = fs.readFileSync(path.join(root, "deck/api/site_peers.py"), "utf8");
  assert.match(plugJs, /hostBase\(host\)\}\/api\/plugins/);
  assert.match(plugJs, /const base = pluginApiBase\(p\)/);
  assert.match(plugJs, /\$\{base\}\/api\/plugins\/\$\{encodeURIComponent\(p\.id\)\}\/ui/);
  assert.match(plugJs, /id: "plugindropbtn"/);
  assert.match(setJs, /loadPlugins\(hostList\.map\(\(x\) => x\.name\)\)/);
  assert.match(peersPy, /extra_headers\["X-Frame-Options"\] = xfo/);
});
