const test = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const path = require("node:path");

const app = (f) => fs.readFileSync(path.join(__dirname, "..", "deck", "static", "app", f), "utf8");

test("editInBox opens the keyboard on a phone", () => {
  const js = app("09-composer.js");
  const body = js.slice(js.indexOf("function editInBox("), js.indexOf("\n}", js.indexOf("function editInBox(")));
  assert.match(body, /removeAttribute\("inputmode"\)/);
  assert.ok(body.indexOf("blur()") < body.indexOf("removeAttribute") && body.indexOf("removeAttribute") < body.indexOf("focus()"));
});

test("Edit and Back to this both use it, and the queue's actions follow the agent's keys", () => {
  const js = app("07-chat.js");
  assert.equal((js.match(/editInBox\(/g) || []).length, 2);
  assert.doesNotMatch(js, /msg\.focus\(\)/);
  assert.match(js, /keys\.includes\("edit"\)/);
  assert.match(js, /keys\.includes\("sendnow"\)/);
});

test("a sent message offers Collapse, and a tap shows a collapsed one again", () => {
  const js = app("07-chat.js");
  const body = js.slice(js.indexOf("function userBubble("), js.indexOf("\nfunction foldable("));
  assert.match(body, /"Collapse"/);
  assert.match(body, /classList\.add\("shut"\)/);
  assert.match(body, /if \(el\.classList\.contains\("shut"\)\) \{ el\.classList\.remove\("shut"\)/);
  assert.match(body, /fold\.hidden = !foldable\(body\)/);
  const css = fs.readFileSync(path.join(__dirname, "..", "deck", "static", "style.css"), "utf8");
  assert.match(css, /\.cmsg\.user\.shut > span \{[^}]*-webkit-line-clamp: 2/);
});

test("a chat shows its scroll bar", () => {
  const css = fs.readFileSync(path.join(__dirname, "..", "deck", "static", "style.css"), "utf8");
  assert.match(css, /\.chatlog \{ scrollbar-width: thin;/);
  assert.doesNotMatch(css, /\.chatlog::-webkit-scrollbar \{ display: none; \}/);
});

test("Ctrl+Enter in a chat sends the waiting messages now", () => {
  const chat = app("07-chat.js");
  const body = chat.slice(chat.indexOf("function sendWaitingNow("), chat.indexOf("\n}", chat.indexOf("function sendWaitingNow(")));
  assert.match(body, /\.qnow:not\(\[disabled\]\)/);
  assert.match(body, /t: "sendnow"/);
  assert.match(chat, /sendNowNext\?\.name === v\.name && Date\.now\(\) - sendNowNext\.at < 10e3[\s\S]*?sendNowNext = null; sendWaitingNow\(v\);/);
});
