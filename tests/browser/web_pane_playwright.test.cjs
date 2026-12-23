const test = require("node:test");
const assert = require("node:assert/strict");
const http = require("node:http");

const DECK = (process.env.DECK_URL || "").replace(/\/$/, "");
let pw = null;
try { pw = require(process.env.PLAYWRIGHT_PATH || "playwright"); } catch {  }
const skip = !DECK ? "set DECK_URL to a running test Deck" : !pw ? "playwright not installed" : false;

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
  const put = await ctx.request.put(`${DECK}/api/settings`, { data: { hosting: true, pcui: uiPercent } });
  assert.ok(put.ok(), `PUT /api/settings failed: ${put.status()}`);
  await ctx.addInitScript((ui) => {
    if (sessionStorage.getItem("seeded")) return;
    sessionStorage.setItem("seeded", "1");
    localStorage.setItem("deck-prefs", JSON.stringify({ pcui: ui }));
    localStorage.setItem("deck-view", "term");
    localStorage.removeItem("deck-web");
  }, uiPercent);
  const page = await ctx.newPage();
  await page.goto(`${DECK}/?pc=1`);
  await page.waitForSelector("#webtab", { state: "visible" });
  return { ctx, page };
}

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
