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

test("closed-chats archive uses modal dialog without delete-all button", () => {
  assert.doesNotMatch(html, /<details id="tabtrash"/);
  assert.match(html, /<button type="button" id="tabtrashbtn" class="tabtrashbtn" aria-label="Archive" title="Archived chats">/);
  assert.match(html, /<dialog id="tabtrashdlg" class="trashdlg">/);
  assert.match(html, /<h2>Archived chats<\/h2>/);
  assert.match(html, /id="tabtrashq"/);
  assert.match(html, /id="tabtrashhosts"/);
  assert.doesNotMatch(html, /id="tabtrashempty"/);
  assert.doesNotMatch(tabsJs, /function emptyTrash\(/);
  assert.match(tabsJs, /function renderTabTrash\(\)/);
  assert.match(tabsJs, /archiveIcon\(\)/);
  assert.match(tabsJs, /\/api\/session-trash`?\)/);
});

test("Chat composer menus and Scripts pad buttons cache in localStorage", () => {
  assert.match(composerJs, /const MENU_CACHE_KEY = "deck-menu-cache"/);
  // Showing, saving and answering cached menus is driven on the page in composer_menus.test.cjs.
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
  // Listing, filling in and closing the palette is driven on the page in composer_send.test.cjs.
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

// The plugins themselves load and proxy across hosts in tests/plugins_page.test.cjs.
test("Settings hands the host list to the plugins, and peers pass plugin frame headers", () => {
  const setJs = fs.readFileSync(path.join(root, "deck/static/app/13-settings.js"), "utf8");
  const peersPy = fs.readFileSync(path.join(root, "deck/api/site_peers.py"), "utf8");
  assert.match(setJs, /loadPlugins\(hostList\.map\(\(x\) => x\.name\)\)/);
  assert.match(peersPy, /extra_headers\["X-Frame-Options"\] = xfo/);
});
