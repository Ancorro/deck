// ---- the terminal: the open session on screen (xterm.js over a WebSocket to its host), touch scrolling ----
import {
  $, fullName, h, isDraft, KEYS, listSessions, poll, S, shownTheme, termFont, toast, wide, wsPath,
} from "./01-core.js";
import { placeHarness, saveState, sessionKey, show } from "./02-prefs.js";
import { renderChips } from "./05-tabs.js";
import { attachChat, chatShown, noteChats, parkChat, queueChatPayload, refreshBars, setChatShell, chatShell } from "./07-chat.js";
import { useDraft } from "./09-composer.js";
import { projBar } from "./10-shelf.js";
import { openLink } from "./11-review.js";

function openSession(name) {
  name = fullName(name);
  if (S.attached !== name && !(S.chatView && S.chatNames.has(name))) detach();
  useDraft(name);
  S.attached = name;
  show("term", false);
  attach(name);
}

// Fallback when nothing is selected: the newest running session. With none the screen stays empty.
async function attachNewest() {
  try {
    await poll();
    const newest = S.sessions.filter((s) => s.running).sort((a, b) => b.created - a.created)[0];
    if (!newest) return;
    useDraft(newest.name); S.attached = newest.name; attach(newest.name); poll();
  }
  catch (e) { toast(e.message); }
}

// The terminal's colours: the pane's background (--pane) and text (--pane-text), the host's LED as cursor.
const LIGHT_ANSI = { black: "#1f1f1d", white: "#6b675f", brightWhite: "#3a3833", yellow: "#9a6b00", brightYellow: "#8a5d00",
  green: "#1c7c33", brightGreen: "#16682a", cyan: "#0e6f7c", brightCyan: "#0b5c67", blue: "#1f5fd1", magenta: "#8b3fb0" };
function termTheme() {
  const cs = getComputedStyle($("#term")), v = (k, d) => cs.getPropertyValue(k).trim() || d;
  const light = shownTheme() === "light";
  const background = v("--pane", light ? "#fafbfc" : "#161920"), foreground = v("--pane-text", light ? "#14171f" : "#eef1f6");
  return { background, foreground, cursor: S.led, cursorAccent: background, selectionBackground: `${S.led}44`, ...(light ? LIGHT_ANSI : {}) };
}

function attach(name) {
  name = fullName(name);
  if (!isDraft(name) && S.prefs[sessionKey()] !== name) saveState({ [sessionKey()]: name });
  if (S.chatNames.has(name)) { attachChat(name); renderChips(); return; }
  if (S.chatView) detach();
  if (S.term) { connectTerminal(name); return; }
  S.term = new Terminal({
    fontSize: termFont(), fontFamily: "'IBM Plex Mono', 'Noto Sans Symbols 2', ui-monospace, monospace", cursorBlink: true, scrollback: 5000,
    theme: termTheme(),
  });
  S.fit = new FitAddon.FitAddon();
  S.term.loadAddon(S.fit);
  if (window.WebLinksAddon) S.term.loadAddon(new WebLinksAddon.WebLinksAddon((ev, url) => { ev.preventDefault(); openLink(url); }));
  const host = h("div", { class: "termhost" });
  $("#term").replaceChildren(host);
  S.term.open(host);
  setTermTyping();
  phoneTyping(host);
  S.fit.fit();
  connectTerminal(name);
  document.fonts?.ready.then(() => {
    if (!S.term) return;
    const f = S.term.options.fontFamily;
    S.term.options.fontFamily = `${f} `; S.term.options.fontFamily = f;
    sendSize();
  });
  const coarse = window.matchMedia("(pointer: coarse)").matches;
  const MOUSE = /^(\x1b\[<\d+;\d+;\d+[Mm]|\x1b\[M[\s\S]{3})+$/;
  S.term.onData((d) => { if (!(coarse && MOUSE.test(d))) send(d); });
  renderChips();
}

function setTermTyping() {
  const box = window.matchMedia("(pointer: coarse)").matches && S.prefs.composer !== false;
  S.term.textarea.readOnly = box;
  if (box) S.term.textarea.setAttribute("inputmode", "none"); else S.term.textarea.removeAttribute("inputmode");
}

let typingReset = () => {};
function phoneTyping(host) {
  const box = S.term.textarea;
  let sent = "";
  const on = () => window.matchMedia("(pointer: coarse)").matches && S.prefs.composer === false;
  const sync = () => {
    const now = box.value;
    let p = 0;
    while (p < sent.length && p < now.length && sent[p] === now[p]) p++;
    const d = "\x7f".repeat([...sent.slice(p)].length) + now.slice(p);
    if (d) send(d);
    sent = now;
  };
  const reset = () => { box.value = ""; sent = ""; };
  for (const type of ["compositionstart", "compositionupdate", "compositionend", "input"]) {
    host.addEventListener(type, (ev) => {
      if (!on() || ev.target !== box) return;
      ev.stopImmediatePropagation();
      if (box.value.includes("\n")) { box.value = box.value.replace(/\n/g, ""); sync(); send("\r"); reset(); return; }
      if (type === "input" || type === "compositionend") sync();
    }, true);
  }
  host.addEventListener("keydown", (ev) => {
    if (!on() || ev.target !== box) return;
    if (ev.isComposing || ev.keyCode === 229 || (ev.key === "Backspace" && box.value)) { ev.stopImmediatePropagation(); return; }
    if (ev.key === "Enter") setTimeout(reset);
  }, true);
  typingReset = () => { if (on()) reset(); };
  box.addEventListener("blur", typingReset);
  box.addEventListener("paste", () => setTimeout(typingReset));
}

function connectTerminal(name) {
  if (S.ws && S.ws.readyState < 2) return;
  clearTimeout(S.reconnectTimer);
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const socket = new WebSocket(`${proto}://${location.host}${wsPath(name)}`);
  S.ws = socket;
  socket.binaryType = "arraybuffer";
  socket.onopen = () => { if (S.ws === socket) { S.term.reset(); sendSize(); } };
  socket.onmessage = (e) => { if (S.ws === socket) S.term.write(new Uint8Array(e.data)); };
  socket.onclose = () => {
    if (S.ws !== socket) return;
    S.ws = null;
    S.term?.write("\r\n\x1b[90m[reconnecting…]\x1b[0m\r\n");
    if (S.view === "term" && S.attached === name && document.visibilityState === "visible") {
      S.reconnectTimer = setTimeout(() => restoreTerminal(), 1500);
    }
  };
}

async function restoreTerminal() {
  if (S.view !== "term" || !S.attached || isDraft(S.attached)) return;
  const name = S.attached;
  try {
    const live = await listSessions();
    noteChats(live);
    if (S.view !== "term" || S.attached !== name) return;
    if (!live.some((s) => s.name === name)) {
      detach(); S.attached = null; saveState({ [sessionKey()]: "" });
      toast("That session has ended");
      if (S.view === "term") await attachNewest();
      return;
    }
    attach(name);
  } catch {
    clearTimeout(S.reconnectTimer);
    S.reconnectTimer = setTimeout(restoreTerminal, 3000);
  }
}

function detach() {
  clearTimeout(S.reconnectTimer);
  detachTermTouch();
  if (S.chatView) parkChat();
  else if (S.ws) { S.ws.onclose = null; S.ws.close(); }
  S.ws = null;
  if (S.term) { S.term.dispose(); S.term = null; }
  S.fit = null;
  if (chatShell) {
    setChatShell(false);
    document.querySelector(":is(.keybar, #say, .brand) .chatstatus")?.remove();
    $("#term").after($(".keybar"));
    $(".keybar").after($("#say"));
    $("#attach").hidden = true;
    $("#term").before($("#agentbar"));
    $("#term").replaceChildren();
    $("#term").classList.remove("chat");
    projBar.hidden = true;
    $("#say").hidden = S.prefs.composer === false;
    placeHarness();
    $("#agentbar").hidden = true;
    delete $("#agentbar").dataset.key;
    $("#shelf").hidden = true;
  }
}

// ---- input to the session ----
function send(d) { if (S.ws?.readyState !== 1) return false; S.ws.send(JSON.stringify({ t: "in", d })); return true; }
const VIA = window.Capacitor ? "phone app" : matchMedia("(pointer: coarse)").matches && !wide.matches ? "phone browser" : "PC browser";
function say(d, extra = null) {
  const payload = { t: "say", d, via: VIA, ...(extra || {}) };
  if (S.ws?.readyState === 1) { S.ws.send(JSON.stringify(payload)); return true; }
  if (S.chatView && !isDraft(S.chatView.name)) return queueChatPayload(S.chatView, payload);
  return false;
}
if (wide.matches) {
  history.pushState({ deckBack: true }, "");
  window.addEventListener("popstate", () => {
    if (!wide.matches) return;
    history.pushState({ deckBack: true }, "");
    if (S.view === "term" && S.ws?.readyState === 1) S.ws.send(JSON.stringify({ t: "prevprompt" }));
  });
}
function sendSize() {
  if (!S.term || S.ws?.readyState !== 1) return;
  S.fit.fit();
  S.ws.send(JSON.stringify({ t: "resize", cols: S.term.cols, rows: S.term.rows }));
}

let termTouch = null, fling = 0, scrollOwed = 0, scrollRaf = 0;
const termSurface = $("#term");
const lineHeight = () => Math.max(1, termSurface.clientHeight / (S.term?.rows || 1));
function scrollBy(lines) {
  scrollOwed += lines;
  if (!scrollRaf) scrollRaf = requestAnimationFrame(() => {
    scrollRaf = 0;
    const n = Math.trunc(scrollOwed);
    if (!n || !S.term) return;
    scrollOwed -= n;
    if (S.term.buffer.active.type === "alternate") {
      if (S.ws?.readyState === 1) S.ws.send(JSON.stringify({ t: "scroll", lines: n }));
    } else S.term.scrollLines(n);
  });
}
function detachTermTouch() {
  cancelAnimationFrame(fling); fling = 0;
  cancelAnimationFrame(scrollRaf); scrollRaf = 0;
  scrollOwed = 0;
  const el = termTouch?.el;
  if (el) {
    el.removeEventListener("touchmove", termMove);
    el.removeEventListener("touchend", termEnd);
    el.removeEventListener("touchcancel", termEnd);
  }
  termTouch = null;
}
termSurface.addEventListener("touchstart", (ev) => {
  detachTermTouch();
  termTouch = ev.touches.length === 1 ? { y: ev.touches[0].clientY, moved: false, track: [] } : null;
  const el = ev.target;
  if (!termTouch || el === termSurface) return;
  el.addEventListener("touchmove", termMove, { passive: false });
  el.addEventListener("touchend", termEnd);
  el.addEventListener("touchcancel", termEnd);
  termTouch.el = el;
}, { passive: true, capture: true });
function termMove(ev) {
  if (ev.deckSeen) return;
  ev.deckSeen = true;
  if (!termTouch || ev.touches.length !== 1 || !S.term) return;
  const y = ev.touches[0].clientY;
  const delta = termTouch.y - y;
  if (!termTouch.moved && Math.abs(delta) < 8) return;
  termTouch.moved = true;
  termTouch.y = y;
  ev.preventDefault();
  ev.stopImmediatePropagation();
  const now = performance.now();
  termTouch.track = termTouch.track.filter((p) => now - p.t < 100).concat({ t: now, y });
  scrollBy(delta / lineHeight());
}
function termEnd(ev) {
  if (ev.deckSeen) return;
  ev.deckSeen = true;
  const tr = ev.type === "touchend" && termTouch?.moved ? termTouch.track : [];
  detachTermTouch();
  if (tr.length < 2 || performance.now() - tr[tr.length - 1].t > 60) return;
  let v = (tr[0].y - tr[tr.length - 1].y) / Math.max(1, tr[tr.length - 1].t - tr[0].t);
  if (Math.abs(v) < 0.3) return;
  let last = performance.now();
  const step = (now) => {
    const dt = Math.min(50, now - last); last = now;
    scrollBy((v * dt) / lineHeight());
    v *= Math.pow(0.996, dt);
    fling = Math.abs(v) > 0.03 ? requestAnimationFrame(step) : 0;
  };
  fling = requestAnimationFrame(step);
}
termSurface.addEventListener("touchmove", termMove, { passive: false, capture: true });
termSurface.addEventListener("touchend", termEnd, { capture: true });
termSurface.addEventListener("touchcancel", termEnd, { capture: true });

let sizeTimer = 0;
new ResizeObserver(() => {
  clearTimeout(sizeTimer);
  sizeTimer = setTimeout(() => {
    sendSize();
    if (S.chatView && chatShown()) refreshBars(false);
  }, 120);
}).observe($("#term"));
for (const k of document.querySelectorAll(".keys button[data-k]")) k.onclick = () => { typingReset(); send(KEYS[k.dataset.k]); };

export { VIA, attach, attachNewest, detach, openSession, restoreTerminal, say, send, setTermTyping, termTheme };
