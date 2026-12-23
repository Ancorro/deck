const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const root = path.join(__dirname, "..");
const read = (rel) => fs.readFileSync(path.join(root, rel), "utf8");

test("peer messages are sent now, not queued", () => {
  const sessionsApi = read("deck/api/sessions.py");
  assert.match(sessionsApi, /sessions\.chat_command,\s*name,\s*\{"t": "say", "text": text, "from": who, "now": True\}/);
});

test("Split Chat #chat2say submit does not wipe input before reading and fixes Resume TypeError", () => {
  const chatJs = read("deck/static/app/07-chat.js");
  const submitSlice = chatJs.slice(chatJs.indexOf("function submitChat2("), chatJs.indexOf("const setChatShell"));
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

test("Web view uses SSRF-safe /api/web/probe + opaque sandbox proxy fallback", () => {
  const reviewJs = read("deck/static/app/11-review.js");
  assert.match(reviewJs, /\/api\/web\/probe\?url=/);
  assert.match(reviewJs, /\/api\/web\/proxy\?url=/);
  assert.match(reviewJs, /a\.closest\("#webpane, dialog"\)/);
});

test("14-start.js defers side-pane restore until prefsReady, per-view chat2 reconnect, confirmTwice label, and chatpulse CSS", () => {
  const startJs = read("deck/static/app/14-start.js");
  const bootIdx = startJs.indexOf("void prefsReady.then(() => {");
  const paneIdx = startJs.indexOf("loadSavedPane()");
  assert.ok(bootIdx > 0 && paneIdx > bootIdx, "side-pane restore must wait for prefsReady");
  assert.match(startJs, /if \(cv2\) cv2\.socket = closeSocket\(cv2\.socket\);/);

  const chatJs = read("deck/static/app/07-chat.js");
  assert.match(chatJs, /clearTimeout\(v === S\.chatView \? S\.reconnectTimer : v\.reconnectTimer\);/);

  const coreJs = read("deck/static/app/01-core.js");
  assert.match(coreJs, /function confirmTwice\(btn, label = "Tap again"\)/);
  assert.match(coreJs, /btn\.textContent = label;/);

  const css = read("deck/static/style.css");
  assert.match(css, /#chat2pane \.chat2working \.dot \{[^}]*animation:\s*chatpulse\s/);
});

test("Web pane iframes undo the UI-size zoom so Playwright clicks inside them land", () => {
  const css = read("deck/static/style.css");
  assert.match(css, /html \{ zoom: var\(--uizoom, 1\); \}/, "test assumes the page is zoomed by --uizoom");
  assert.match(css, /#webbody iframe \{ zoom: calc\(1 \/ var\(--uizoom, 1\)\); \}/);
});

test("Web pane uses the same in-page embed view in both browser and PC Chrome app", async () => {
  const html = read("deck/static/index.html");
  assert.doesNotMatch(html, /id="websignin"/);
  const reviewJs = read("deck/static/app/11-review.js");
  assert.doesNotMatch(reviewJs, /\/api\/chrome\/pane/);
  assert.doesNotMatch(reviewJs, /display-mode: standalone/);
  assert.doesNotMatch(reviewJs, /chrome-pane/);
  assert.doesNotMatch(reviewJs, /allow-top-navigation/);
  const css = read("deck/static/style.css");
  assert.doesNotMatch(css, /#webpane\.chrome-pane/);

  const { setupDom, load, tick } = require("./frontend_dom.cjs");
  let answer = () => undefined;
  const { document, window } = setupDom({ fetch: (m, url, body) => answer(m, url, body) });
  const appLoc = new URL("http://127.0.0.1:8787/?pc&chrome=1");
  Object.defineProperty(window, "location", { value: appLoc, configurable: true, writable: true });
  Object.defineProperty(globalThis, "location", { value: appLoc, configurable: true, writable: true });
  const origMM = window.matchMedia;
  window.matchMedia = (q) => (/display-mode:\s*standalone/.test(q)
    ? { matches: true, addEventListener() {}, removeEventListener() {} }
    : origMM(q));
  await load("app/14-start.js");
  const review = await load("app/11-review.js");
  await tick(10);

  answer = (m, url) => (url.startsWith("/api/web/probe") ? { url: "https://example.org/app", frameable: false } : undefined);
  await review.openWeb("https://example.org/app", { newTab: true });
  assert.equal(document.querySelector("#webpane").classList.contains("chrome-pane"), false);
  const frame = document.querySelector("#webbody .webtabbody:not([hidden]) iframe");
  assert.equal(frame.src, "/api/web/proxy?url=https%3A%2F%2Fexample.org%2Fapp");
  assert.equal(window.fetches.filter((f) => /\/api\/chrome\/pane/.test(f.url)).length, 0);
});
