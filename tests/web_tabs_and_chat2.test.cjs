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
  const chatJs = read("deck/static/app/07-chat.js");
  const prefsJs = read("deck/static/app/02-prefs.js");
  const reviewJs = read("deck/static/app/11-review.js");
  const codeJs = read("deck/static/app/12-code.js");
  const pluginsJs = read("deck/static/app/13-plugins.js");

  assert.match(chatJs, /let chat2Wanted = false;/);
  assert.match(chatJs, /function setChat2\(on, pickName = "", \{ suspend = false \} = \{\}\)/);
  assert.match(chatJs, /function restoreChat2\(\)/);
  assert.match(chatJs, /registerCoreHooks\(\{ restoreChat2 \}\);/);
  assert.match(chatJs, /localStorage\.setItem\(CHAT2_OPEN_KEY, chat2Wanted \? "1" : ""\)/);

  // Every auxiliary view switch suspends rather than wiping chat2Wanted
  assert.match(prefsJs, /if \(v !== "term" && chat2On\) coreHooks\.setChat2\?\.\(false, "", \{ suspend: true \}\);/);
  assert.match(prefsJs, /if \(v === "term"\) coreHooks\.restoreChat2\?\.\(\);/);
  assert.match(reviewJs, /if \(on && chat2On\) coreHooks\.setChat2\?\.\(false, "", \{ suspend: true \}\);/);
  assert.match(codeJs, /if \(on && chat2On\) coreHooks\.setChat2\?\.\(false, "", \{ suspend: true \}\);/);
  assert.match(pluginsJs, /if \(on && chat2On\) coreHooks\.setChat2\?\.\(false, "", \{ suspend: true \}\);/);

  // Only explicit close button (#chat2close) clears chat2Wanted
  assert.match(chatJs, /\$\("#chat2close"\)\?\.addEventListener\("click", \(\) => setChat2\(false\)\);/);
});
