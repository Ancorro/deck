// Real-browser checks that an agent driving Deck through Playwright can use the Web pane (found 2026-12-09):
//   1. clicks inside a Web pane page land where Playwright aims, with the page at UI size 90%
//      (Chromium gives iframe boxes without the parent's zoom; the fix is `#webbody iframe` undoing --uizoom);
//   2. the pane stays open once a Web tab click takes effect.
//
// Needs a running Deck and Playwright with Chrome or Chromium; skipped otherwise, so CI is unaffected:
//   bash tests/test-deck.sh start 8795
//   DECK_URL=http://127.0.0.1:8795 node --test tests/browser/
// PLAYWRIGHT_PATH points at a playwright package when it isn't resolvable from here (e.g. npm's global one);
// PW_CHANNEL picks the browser (default "chrome", "" for Playwright's bundled Chromium).
const test = require("node:test");
const assert = require("node:assert/strict");
const http = require("node:http");

const DECK = (process.env.DECK_URL || "").replace(/\/$/, "");
let pw = null;
try { pw = require(process.env.PLAYWRIGHT_PATH || "playwright"); } catch { /* skipped below */ }
const skip = !DECK ? "set DECK_URL to a running test Deck" : !pw ? "playwright not installed" : false;

// A page with one button that counts clicks, served on 127.0.0.1 so Deck frames it directly (isLocalWebUrl).
function serveTarget() {
  const html = `<!doctype html><title>target</title><style>body{margin:0;height:100vh;display:grid;place-items:end center}
    button{margin-bottom:40px;width:90px;height:24px}</style>
    <button id=b onclick="this.textContent=String(+this.textContent+1)">0</button>`;
  return new Promise((resolve) => {
    const srv = http.createServer((_, res) => { res.setHeader("content-type", "text/html"); res.end(html); });
    srv.listen(0, "127.0.0.1", () => resolve(srv));
  });
}

async function openDeckAt(browser, uiPercent) {
  const ctx = await browser.newContext({ viewport: { width: 1600, height: 900 } });
  // UI size lives in the server's settings (the page replaces its cached copy with them on load). Saving them
  // also writes the settings file, so a fresh test Deck skips the "Host sessions?" dialog over the tab bar.
  const put = await ctx.request.put(`${DECK}/api/settings`, { data: { hosting: true, pcui: uiPercent } });
  assert.ok(put.ok(), `PUT /api/settings failed: ${put.status()}`);
  await ctx.addInitScript((ui) => {
    if (sessionStorage.getItem("seeded")) return;
    sessionStorage.setItem("seeded", "1");
    localStorage.setItem("deck-prefs", JSON.stringify({ pcui: ui }));  // first paint, before the settings load
    localStorage.setItem("deck-view", "term");
    localStorage.removeItem("deck-web");
  }, uiPercent);
  const page = await ctx.newPage();
  await page.goto(`${DECK}/?pc=1`);
  await page.waitForSelector("#webtab", { state: "visible" });
  return { ctx, page };
}

// The tab bar shows before the page scripts attach their handlers, so an agent clicks until the pane opens.
async function openWebPane(page) {
  for (let i = 0; i < 40 && !(await page.locator("#webpane").isVisible()); i++) {
    await page.click("#webtab");
    await page.waitForTimeout(250);
  }
  assert.ok(await page.locator("#webpane").isVisible(), "Web pane never opened");
}

async function loadInPane(page, url) {
  await page.fill("#webaddr", url);
  await page.press("#webaddr", "Enter");
  const frame = await (async () => {
    for (let i = 0; i < 40; i++) {
      const f = page.frames().find((x) => x.url().startsWith(url));
      if (f) return f;
      await page.waitForTimeout(250);
    }
  })();
  assert.ok(frame, `no frame for ${url}`);
  await frame.waitForSelector("#b");
  return frame;
}

test("Playwright clicks land inside the Web pane at UI size 90% and 100%", { skip, timeout: 120000 }, async () => {
  const srv = await serveTarget();
  const url = `http://127.0.0.1:${srv.address().port}/`;
  const channel = process.env.PW_CHANNEL ?? "chrome";
  const browser = await pw.chromium.launch({ headless: true, ...(channel ? { channel } : {}) });
  try {
    for (const ui of [90, 100]) {
      const { ctx, page } = await openDeckAt(browser, ui);
      await openWebPane(page);
      const zoom = await page.evaluate(() => getComputedStyle(document.documentElement).zoom);
      assert.equal(Number(zoom), ui / 100, `page zoom should follow pcui=${ui}`);
      const frame = await loadInPane(page, url);
      await frame.click("#b", { timeout: 5000 });
      await frame.click("#b", { timeout: 5000 });
      assert.equal(await frame.textContent("#b"), "2", `both clicks should hit the button at UI size ${ui}%`);
      assert.ok(await page.locator("#webpane").isVisible(), "Web pane should stay open");
      await ctx.close();
    }
  } finally {
    await browser.close();
    srv.close();
  }
});
