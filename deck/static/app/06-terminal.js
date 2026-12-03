// ---- the terminal: the open session on screen (xterm.js over a WebSocket to its host), touch scrolling ----
import {
  $, KEYS, attached, chatNames, chatView, fit, fullName, h, isDraft, led, listSessions, poll, prefs,
  reconnectTimer, sessions, setAttached, setFit, setReconnectTimer, setTerm, setWs,
  shownTheme, term, termFont, toast, view, wide, ws, wsPath,
} from "./01-core.js";
import { placeHarness, saveState, sessionKey, show } from "./02-prefs.js";
import { renderChips } from "./05-tabs.js";
import { attachChat, chatShown, noteChats, parkChat, queueChatPayload, refreshBars, setChatShell, chatShell } from "./07-chat.js";
import { useDraft } from "./09-composer.js";
import { projBar } from "./10-shelf.js";
import { openLink } from "./11-review.js";

function openSession(name) {
  name = fullName(name);
  if (attached !== name && !(chatView && chatNames.has(name))) detach();
  useDraft(name);
  setAttached(name);
  show("term", false);
  attach(name);
}

// Fallback when nothing is selected: the newest running session. With none the screen stays empty.
async function attachNewest() {
  try {
    await poll();
    const newest = sessions.filter((s) => s.running).sort((a, b) => b.created - a.created)[0];
    if (!newest) return;
    useDraft(newest.name); setAttached(newest.name); attach(newest.name); poll();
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
  return { background, foreground, cursor: led, cursorAccent: background, selectionBackground: `${led}44`, ...(light ? LIGHT_ANSI : {}) };
}

function attach(name) {
  name = fullName(name);
  if (!isDraft(name) && prefs[sessionKey()] !== name) saveState({ [sessionKey()]: name });
  if (chatNames.has(name)) { attachChat(name); renderChips(); return; }
  if (chatView) detach();
  if (term) { connectTerminal(name); return; }
  setTerm(new Terminal({
    fontSize: termFont(), fontFamily: "'IBM Plex Mono', 'Noto Sans Symbols 2', ui-monospace, monospace", cursorBlink: true, scrollback: 5000,
    theme: termTheme(),
  }));
  setFit(new FitAddon.FitAddon());
  term.loadAddon(fit);
  if (window.WebLinksAddon) term.loadAddon(new WebLinksAddon.WebLinksAddon((ev, url) => { ev.preventDefault(); openLink(url); }));
  const host = h("div", { class: "termhost" });
  $("#term").replaceChildren(host);
  term.open(host);
  setTermTyping();
  phoneTyping(host);
  fit.fit();
  connectTerminal(name);
  document.fonts?.ready.then(() => {
    if (!term) return;
    const f = term.options.fontFamily;
    term.options.fontFamily = `${f} `; term.options.fontFamily = f;
    sendSize();
  });
  const coarse = window.matchMedia("(pointer: coarse)").matches;
  const MOUSE = /^(\x1b\[<\d+;\d+;\d+[Mm]|\x1b\[M[\s\S]{3})+$/;
  term.onData((d) => { if (!(coarse && MOUSE.test(d))) send(d); });
  renderChips();
}

function setTermTyping() {
  const box = window.matchMedia("(pointer: coarse)").matches && prefs.composer !== false;
  term.textarea.readOnly = box;
  if (box) term.textarea.setAttribute("inputmode", "none"); else term.textarea.removeAttribute("inputmode");
}

let typingReset = () => {};
function phoneTyping(host) {
  const box = term.textarea;
  let sent = "";
  const on = () => window.matchMedia("(pointer: coarse)").matches && prefs.composer === false;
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
  if (ws && ws.readyState < 2) return;
  clearTimeout(reconnectTimer);
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const socket = new WebSocket(`${proto}://${location.host}${wsPath(name)}`);
  setWs(socket);
  socket.binaryType = "arraybuffer";
  socket.onopen = () => { if (ws === socket) { term.reset(); sendSize(); } };
  socket.onmessage = (e) => { if (ws === socket) term.write(new Uint8Array(e.data)); };
  socket.onclose = () => {
    if (ws !== socket) return;
    setWs(null);
    term?.write("\r\n\x1b[90m[reconnecting…]\x1b[0m\r\n");
    if (view === "term" && attached === name && document.visibilityState === "visible") {
      setReconnectTimer(setTimeout(() => restoreTerminal(), 1500));
    }
  };
}

async function restoreTerminal() {
  if (view !== "term" || !attached || isDraft(attached)) return;
  const name = attached;
  try {
    const live = await listSessions();
    noteChats(live);
    if (view !== "term" || attached !== name) return;
    if (!live.some((s) => s.name === name)) {
      detach(); setAttached(null); saveState({ [sessionKey()]: "" });
      toast("That session has ended");
      if (view === "term") await attachNewest();
      return;
    }
    attach(name);
  } catch {
    clearTimeout(reconnectTimer);
    setReconnectTimer(setTimeout(restoreTerminal, 3000));
  }
}

function detach() {
  clearTimeout(reconnectTimer);
  detachTermTouch();
  if (chatView) parkChat();
  else if (ws) { ws.onclose = null; ws.close(); }
  setWs(null);
  if (term) { term.dispose(); setTerm(null); }
  setFit(null);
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
    $("#say").hidden = prefs.composer === false;
    placeHarness();
    $("#agentbar").hidden = true;
    delete $("#agentbar").dataset.key;
    $("#shelf").hidden = true;
  }
}

// ---- input to the session ----
function send(d) { if (ws?.readyState !== 1) return false; ws.send(JSON.stringify({ t: "in", d })); return true; }
const VIA = window.Capacitor ? "phone app" : matchMedia("(pointer: coarse)").matches && !wide.matches ? "phone browser" : "PC browser";
function say(d, extra = null) {
  const payload = { t: "say", d, via: VIA, ...(extra || {}) };
  if (ws?.readyState === 1) { ws.send(JSON.stringify(payload)); return true; }
  if (chatView && !isDraft(chatView.name)) return queueChatPayload(chatView, payload);
  return false;
}
if (wide.matches) {
  history.pushState({ deckBack: true }, "");
  window.addEventListener("popstate", () => {
    if (!wide.matches) return;
    history.pushState({ deckBack: true }, "");
    if (view === "term" && ws?.readyState === 1) ws.send(JSON.stringify({ t: "prevprompt" }));
  });
}
function sendSize() {
  if (!term || ws?.readyState !== 1) return;
  fit.fit();
  ws.send(JSON.stringify({ t: "resize", cols: term.cols, rows: term.rows }));
}

let termTouch = null, fling = 0, scrollOwed = 0, scrollRaf = 0;
const termSurface = $("#term");
const lineHeight = () => Math.max(1, termSurface.clientHeight / (term?.rows || 1));
function scrollBy(lines) {
  scrollOwed += lines;
  if (!scrollRaf) scrollRaf = requestAnimationFrame(() => {
    scrollRaf = 0;
    const n = Math.trunc(scrollOwed);
    if (!n || !term) return;
    scrollOwed -= n;
    if (term.buffer.active.type === "alternate") {
      if (ws?.readyState === 1) ws.send(JSON.stringify({ t: "scroll", lines: n }));
    } else term.scrollLines(n);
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
  if (!termTouch || ev.touches.length !== 1 || !term) return;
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
    if (chatView && chatShown()) refreshBars(false);
  }, 120);
}).observe($("#term"));
for (const k of document.querySelectorAll(".keys button[data-k]")) k.onclick = () => { typingReset(); send(KEYS[k.dataset.k]); };

export { VIA, attach, attachNewest, detach, openSession, restoreTerminal, say, send, setTermTyping, termTheme };
