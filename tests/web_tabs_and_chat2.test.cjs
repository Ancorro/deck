const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const root = path.join(__dirname, "..");
const read = (rel) => fs.readFileSync(path.join(root, rel), "utf8");

test("Web view has compact tab strip, Google button, omnibox, expand toggle, and slimmer chrome", () => {
  const html = read("deck/static/index.html");
  const css = read("deck/static/style.css");
  const webSection = html.slice(html.indexOf('<section id="webpane"'), html.indexOf("</section>", html.indexOf('<section id="webpane"')));
  assert.match(webSection, /<div class="webtabbar">[\s\S]*?<div id="webtabs"[^>]*role="tablist"[\s\S]*?<button[^>]+id="webnew"/);
  assert.match(webSection, /<form class="dochead" id="webform">[\s\S]*?<button[^>]+id="webgoogle"[\s\S]*?<input id="webaddr"[\s\S]*?<button[^>]+id="webreload"[\s\S]*?<button[^>]+id="webwide"[\s\S]*?<a id="webout"/);
  assert.match(css, /#app\.review\.webwide #screencol,\s*#app\.review\.webwide #docgrip \{ display: none; \}/);
  assert.match(css, /#app\.review\.webwide #webpane:not\(\[hidden\]\) \{ flex: 1 1 0; \}/);
  assert.match(css, /\.webtabbody\[hidden\] \{ display: none; \}/);
});

test("normalizeWebUrl & webTabLabel handle Google embedding, search queries, local hosts, and regular URLs", () => {
  const js = read("deck/static/app/11-review.js");
  const start = js.indexOf("const isGoogleHost =");
  const end = js.indexOf("function saveWebTabs()");
  const slice = js.slice(start, end);

  for (const hasDeckHost of [false, true]) {
    const ctx = { deckHost: hasDeckHost ? () => {} : null, URL, encodeURIComponent };
    vm.createContext(ctx);
    vm.runInContext(`${slice}\nthis.normalizeWebUrl = normalizeWebUrl; this.isEmbeddableGoogleUrl = isEmbeddableGoogleUrl; this.webTabLabel = webTabLabel;`, ctx);

    if (!hasDeckHost) {
      assert.equal(ctx.normalizeWebUrl("google.com"), "https://www.google.com/webhp?igu=1");
      assert.equal(ctx.normalizeWebUrl("https://www.google.com/"), "https://www.google.com/webhp?igu=1");
      assert.equal(ctx.normalizeWebUrl("https://www.google.com/search?q=deck"), "https://www.google.com/search?q=deck&igu=1");
      assert.equal(ctx.normalizeWebUrl("python asyncio lock"), "https://www.google.com/search?igu=1&q=python+asyncio+lock");
      assert.equal(ctx.isEmbeddableGoogleUrl("https://www.google.com/webhp?igu=1"), true);
      assert.equal(ctx.isEmbeddableGoogleUrl("https://www.google.com/search?igu=1&q=hi"), true);
      assert.equal(ctx.isEmbeddableGoogleUrl("https://www.google.com/"), false);
    } else {
      assert.equal(ctx.normalizeWebUrl("python asyncio lock"), "https://www.google.com/search?q=python%20asyncio%20lock");
    }
    assert.equal(ctx.normalizeWebUrl("localhost:3000/app"), "http://localhost:3000/app");
    assert.equal(ctx.normalizeWebUrl("127.0.0.1:8080"), "http://127.0.0.1:8080/");
    assert.equal(ctx.normalizeWebUrl("github.com/Ancorro"), "https://github.com/Ancorro");
    assert.equal(ctx.normalizeWebUrl("javascript:alert(1)"), "");
    assert.equal(ctx.webTabLabel("https://www.google.com/webhp?igu=1"), "Google");
    assert.equal(ctx.webTabLabel("https://www.google.com/search?igu=1&q=hello+world"), "Google: hello world");
    assert.equal(ctx.webTabLabel("https://github.com/Ancorro/deck"), "github.com/Ancorro/deck");
  }
});

test("Double-pane chat suspends on view switches and restores when returning to Chat", () => {
  const { setupDom, load } = require("./frontend_dom.cjs");
  return (async () => {
    setupDom({ wide: true });
    const { S } = await load("app/01-core.js");
    const { setPane, restorePane } = await load("app/02-prefs.js");
    S.sessions = [
      { name: "home/s1", host: "home", type: "claude", label: "Claude", chat: true, running: true, created: 1 },
      { name: "home/s2", host: "home", type: "codex", label: "Codex", chat: true, running: true, created: 2 },
    ];
    S.attached = "home/s1";
    setPane({ k: "chat2" });
    assert.equal(S.pane.k, "chat2");
    assert.equal(S.chat2Wanted, true);
    assert.equal(document.getElementById("chat2pane").hidden, false);

    // Switching to Web/Code/Board suspends chat2 without clearing chat2Wanted
    setPane({ k: "web" });
    assert.equal(S.pane.k, "web");
    assert.equal(S.chat2Wanted, true);
    assert.equal(document.getElementById("chat2pane").hidden, true);
    assert.equal(document.getElementById("webpane").hidden, false);

    setPane({ k: "code" });
    assert.equal(S.pane.k, "code");
    assert.equal(S.chat2Wanted, true);
    assert.equal(document.getElementById("webpane").hidden, true);
    assert.equal(document.getElementById("codepane").hidden, false);

    // Returning to Chat restores chat2
    restorePane();
    assert.equal(S.pane.k, "chat2");
    assert.equal(document.getElementById("chat2pane").hidden, false);

    // Explicit close clears chat2Wanted
    document.getElementById("chat2close").click();
    assert.equal(S.pane.k, "none");
    assert.equal(S.chat2Wanted, false);
    restorePane();
    assert.equal(S.pane.k, "none");
  })();
});
