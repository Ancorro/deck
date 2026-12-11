const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const root = path.join(__dirname, "..");
const read = (rel) => fs.readFileSync(path.join(root, rel), "utf8");

test("Agy native queue and peer sendnow flags remain enabled", () => {
  const agy = read("deck/bridge/agy.py");
  const sessionsApi = read("deck/api/sessions.py");
  assert.match(agy, /class Agy\(JsonRpcAdapter\):[\s\S]*?NATIVE_QUEUE = True/);
  assert.match(sessionsApi, /sessions\.chat_command,\s*name,\s*\{"t": "say", "text": text, "from": who, "now": True\}/);
});

test("Split Chat #chat2say submit does not wipe input before reading and fixes Resume TypeError", () => {
  const chatJs = read("deck/static/app/07-chat.js");
  const submitSlice = chatJs.slice(chatJs.indexOf('$("#chat2say")?.addEventListener("submit"'), chatJs.indexOf("registerCoreHooks("));
  assert.match(submitSlice, /stopChat2Dictation\(true\);/);
  assert.doesNotMatch(submitSlice, /useChat2Draft\(null\);/, "#chat2say submit must not wipe input with useChat2Draft(null)");
  assert.match(submitSlice, /if \(!typed\.startsWith\("\/"\)\) setOptimisticWorking\(v, true\);/);
  assert.match(chatJs, /popMenu\([\s\S]*?e\.currentTarget\);/);

  const composerJs = read("deck/static/app/09-composer.js");
  const harnessSlice = composerJs.slice(composerJs.indexOf("function openChat2Harness("), composerJs.indexOf("const menuCache = new Map()"));
  assert.match(harnessSlice, /b\.dataset\.cmd = "\/resume"/);
  assert.doesNotMatch(harnessSlice, /Object\.assign\(document\.createElement\("button"\),\s*\{[^}]*dataset:/);
});

test("/btw prev/next nav buttons omit disabled attribute when enabled", () => {
  const chatJs = read("deck/static/app/07-chat.js");
  assert.match(chatJs, /disabled:\s*idx <= 0 \? "" : null/);
  assert.match(chatJs, /disabled:\s*idx >= v\.btws\.length - 1 \? "" : null/);
});

test("Web view uses SSRF-safe /api/web/probe + opaque sandbox proxy fallback and hardens deckHost guards", () => {
  const reviewJs = read("deck/static/app/11-review.js");
  assert.match(reviewJs, /function syncHost\(/);
  assert.match(reviewJs, /!webUrl \|\| r\.width < 40 \|\| r\.height < 40[\s\S]*?dialog\[open\], #tabmenu/);
  assert.match(reviewJs, /api\("GET", `\/api\/web\/probe\?url=\$\{encodeURIComponent\(url\)\}`\)/);
  assert.match(reviewJs, /src: `\/api\/web\/proxy\?url=\$\{encodeURIComponent\(finalUrl\)\}`/);
  assert.match(reviewJs, /sandbox: "allow-scripts allow-forms allow-popups allow-popups-to-escape-sandbox"/);
  assert.doesNotMatch(reviewJs, /src: `\/api\/web\/proxy[\s\S]{0,200}allow-same-origin/);
  assert.match(reviewJs, /e\.data\?\.type !== "deck-web-nav"/);
  assert.match(reviewJs, /a\.closest\("#webpane, dialog"\)/);
});

test("14-start.js defers side-pane restore until prefsReady, per-view chat2 reconnect, confirmTwice label, and chatpulse CSS", () => {
  const startJs = read("deck/static/app/14-start.js");
  const bootIdx = startJs.indexOf("await prefsReady;");
  const webIdx = startJs.indexOf('localStorage.getItem("deck-web")');
  assert.ok(bootIdx > 0 && webIdx > bootIdx, "deck-web/code/plugins restore must wait for prefsReady");
  assert.match(startJs, /if \(cv2\?\.socket\) \{ cv2\.socket\.onclose = null; cv2\.socket\.close\(\); cv2\.socket = null; \}/);

  const chatJs = read("deck/static/app/07-chat.js");
  assert.match(chatJs, /if \(v === chatView\) clearTimeout\(reconnectTimer\);\s*else clearTimeout\(v\.reconnectTimer\);/);

  const coreJs = read("deck/static/app/01-core.js");
  assert.match(coreJs, /function confirmTwice\(btn, label = "Tap again"\)/);
  assert.match(coreJs, /btn\.textContent = label;/);

  const css = read("deck/static/style.css");
  assert.match(css, /#chat2pane \.chat2working \.dot \{[^}]*animation:\s*chatpulse\s/);
});

test("Web pane iframes undo the UI-size zoom so Playwright clicks inside them land", () => {
  // Chromium reports iframe element boxes without a zoomed parent's zoom, so at UI size 90% Playwright clicks
  // inside the Web pane landed 1/0.9 too far right and down (found 2026-12-09).
  const css = read("deck/static/style.css");
  assert.match(css, /html \{ zoom: var\(--uizoom, 1\); \}/, "test assumes the page is zoomed by --uizoom");
  assert.match(css, /#webbody iframe \{ zoom: calc\(1 \/ var\(--uizoom, 1\)\); \}/);
});

test("Web pane in Deck Chrome app uses /api/chrome/pane, hides duplicate Deck chrome, and has no popup sign-in button", () => {
  const html = read("deck/static/index.html");
  assert.doesNotMatch(html, /id="websignin"/);
  const reviewJs = read("deck/static/app/11-review.js");
  assert.match(reviewJs, /\/api\/chrome\/pane/);
  assert.match(reviewJs, /display-mode: standalone/);
  assert.match(reviewJs, /classList\.add\("chrome-pane"\)/);
  assert.doesNotMatch(reviewJs, /allow-top-navigation/);
  const css = read("deck/static/style.css");
  assert.match(css, /#webpane\.chrome-pane > \.webtabbar, #webpane\.chrome-pane > #webform \{ display: none; \}/);
});
