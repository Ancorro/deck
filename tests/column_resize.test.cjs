const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { setupDom, load, Ev } = require("./frontend_dom.cjs");

const root = path.join(__dirname, "..");
const read = (rel) => fs.readFileSync(path.join(root, rel), "utf8");

function outsidePc(text) {
  let out = "", i = 0;
  for (const m of text.matchAll(/:where\(html\.pc\)\s*\{/g)) {
    if (m.index < i) continue;
    out += text.slice(i, m.index);
    let depth = 1, j = m.index + m[0].length;
    for (; depth && j < text.length; j++) depth += text[j] === "{" ? 1 : text[j] === "}" ? -1 : 0;
    i = j;
  }
  return out + text.slice(i);
}

function dragGrip(grip, startX, endX) {
  grip.dispatchEvent(new Ev("pointerdown", { button: 0, pointerId: 1, clientX: startX, clientY: 100 }));
  grip.dispatchEvent(new Ev("pointermove", { pointerId: 1, clientX: endX, clientY: 100 }));
  grip.dispatchEvent(new Ev("pointerup", { pointerId: 1, clientX: endX, clientY: 100 }));
}

test("HTML defines vertical separator resize grips for all five PC column boundaries", () => {
  const html = read("deck/static/index.html");
  for (const id of ["padgrip", "docgrip", "shelfgrip", "codetreegrip", "skillgrip"]) {
    const re = new RegExp(`<div id="${id}"[^>]*role="separator"[^>]*aria-orientation="vertical"[^>]*>`);
    assert.match(html, re, `missing vertical separator #${id}`);
  }
});

test("desktop session and folder titles stay on one line without ellipses", () => {
  const css = read("deck/static/style.css");
  const rule = css.split("#padcol:not(.shut) .chip :is(.csub, .fname) {")[1].split("}")[0];
  assert.match(rule, /white-space: nowrap/);
  assert.match(rule, /overflow: hidden/);
  assert.match(rule, /text-overflow: clip/);
  assert.doesNotMatch(rule, /font-size|ellipsis/);
});

test("CSS hides column grips on mobile and shows each grip only when its PC column is open", () => {
  const css = read("deck/static/style.css");
  const phoneCss = outsidePc(css);
  assert.match(phoneCss, /#docpane, #docgrip, \.colgrip,[\s\S]*?display:\s*none;/);
  assert.match(css, /#padcol:not\(\.shut\) \+ #padgrip \{ display: block; \}/);
  assert.match(css, /#app\.review:not\(\.coding\) \.termwrap:has\(> #shelf:not\(\[hidden\]\):not\(\.shut\)\) > #shelfgrip \{ display: block; order: 3; \}/);
  assert.match(css, /#app\.coding \.termwrap:has\(> #codetree:not\(\[hidden\]\)\) > #codetreegrip \{ display: block; order: 3; \}/);
  assert.match(css, /\.termwrap:has\(> #skillshelf:not\(\[hidden\]\):not\(\.shut\)\) > #skillgrip \{ display: block; order: 5; \}/);
  assert.match(css, /#app\.review #shelf:not\(\.shut\) \{ width: var\(--shelfw, 268px\); \}/);
  assert.match(css, /#skillshelf:not\(\[hidden\]\) \{ width: var\(--skillw, 256px\); order: 5; \}/);
  assert.match(css, /#codetree \{ flex: none; width: var\(--codetreew, 268px\);/);
  assert.match(css, /#skillshelf\.shut \{ display: none; \}/);
  assert.match(css, /#shelf\.shut \{ width: 30px; \}/);
});

test("dragging sidebar and split-pane grips updates CSS variables, clamps bounds, persists, and resets on dblclick", async () => {
  const { document, window } = setupDom({ wide: true });
  document.querySelector(".termwrap").clientWidth = 1400;
  document.querySelector("#padcol").clientWidth = 200;
  document.querySelector("#shelf").clientWidth = 268;
  document.querySelector("#codetree").clientWidth = 268;
  document.querySelector("#skillshelf").clientWidth = 256;
  document.querySelector("#screencol").clientWidth = 500;
  document.querySelector("#docpane").clientWidth = 500;
  document.querySelector("#docgrip").clientWidth = 6;

  await load("app/02-prefs.js?colresize=1");
  const app = document.querySelector("#app");

  dragGrip(document.querySelector("#padgrip"), 200, 290);
  assert.equal(app.style.getPropertyValue("--padcolw"), "290px");
  assert.equal(window.localStorage.getItem("deck-padcol-w"), "290");
  dragGrip(document.querySelector("#padgrip"), 200, 999);
  assert.equal(app.style.getPropertyValue("--padcolw"), "480px");
  document.querySelector("#padgrip").dispatchEvent(new Ev("dblclick"));
  assert.equal(app.style.getPropertyValue("--padcolw"), "");
  assert.equal(window.localStorage.getItem("deck-padcol-w"), "0");

  for (const [gripId, cssVar, key, startW, dx, wantW, minW] of [
    ["#shelfgrip", "--shelfw", "deck-shelf-w", 268, -80, "348px", "160px"],
    ["#codetreegrip", "--codetreew", "deck-codetree-w", 268, -60, "328px", "160px"],
    ["#skillgrip", "--skillw", "deck-skillshelf-w", 256, -44, "300px", "160px"],
  ]) {
    const grip = document.querySelector(gripId);
    dragGrip(grip, 900, 900 + dx);
    assert.equal(app.style.getPropertyValue(cssVar), wantW, gripId);
    assert.equal(window.localStorage.getItem(key), String(startW - dx), key);
    dragGrip(grip, 900, 1400);
    assert.equal(app.style.getPropertyValue(cssVar), minW, `${gripId} min clamp`);
    grip.dispatchEvent(new Ev("dblclick"));
    assert.equal(app.style.getPropertyValue(cssVar), "", `${gripId} reset`);
    assert.equal(window.localStorage.getItem(key), "0", `${key} reset`);
  }

  const docGrip = document.querySelector("#docgrip");
  dragGrip(docGrip, 503, 703);
  assert.equal(app.style.getPropertyValue("--chatfr"), "0.7");
  assert.equal(app.style.getPropertyValue("--docfr"), "0.30000000000000004");
  assert.equal(window.localStorage.getItem("deck-review-split"), "0.7");
  docGrip.dispatchEvent(new Ev("dblclick"));
  assert.equal(app.style.getPropertyValue("--chatfr"), "0.5");
  assert.equal(app.style.getPropertyValue("--docfr"), "0.5");
  assert.equal(window.localStorage.getItem("deck-review-split"), "0");
});

test("saved column widths restore from localStorage on load", async () => {
  const { document } = setupDom({
    wide: true,
    storage: {
      "deck-padcol-w": "240",
      "deck-shelf-w": "310",
      "deck-codetree-w": "330",
      "deck-skillshelf-w": "290",
    },
  });
  await load("app/02-prefs.js?colrestore=1");
  const app = document.querySelector("#app");
  assert.equal(app.style.getPropertyValue("--padcolw"), "240px");
  assert.equal(app.style.getPropertyValue("--shelfw"), "310px");
  assert.equal(app.style.getPropertyValue("--codetreew"), "330px");
  assert.equal(app.style.getPropertyValue("--skillw"), "290px");
});

test("folding a visible skill lets chat use all remaining desktop space", () => {
  const css = read("deck/static/style.css");
  const selector = "html.pc #app.review:has(#docpane.skillfolded:not([hidden])) #screencol";
  assert.match(css.split(selector)[1].split("}")[0], /flex-grow: 1;/);
});
