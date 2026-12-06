// ---- chat sessions: agents run under the bridge (deck/bridge/); the page shows its events as a chat ----
import {
  $, AGENT_NAME, HOME_HOST, ICON, api, attached, chat2On, chatView, copyText, dropDraft, fit, getDraft, h, hostBase, hostOf,
  hostsSeen, icon, isDraft, menuReq, popMenu, prefs, reconnectTimer, registerCoreHooks, route, sessions, setAttached,
  setChat2On, setChatNames, setChatView, setReconnectTimer, setWs, term, tint, toast, uiZoom, upsertSession, view,
  wide, ws, wsPath,
} from "./01-core.js";
import { closeAuxPanes, placeHarness, saveState, sessionKey, syncSplit } from "./02-prefs.js";
import { materializeDraft, openNew } from "./05-tabs.js";
import { VIA, detach, openSession, restoreTerminal } from "./06-terminal.js";
import { chatMarkdown } from "./08-markdown.js";
import {
  cleanHistoryText, closeChat2Palette, closeMenu, editInBox, fillMenu, fitMsg, handleChat2HistoryKey,
  handleChat2PaletteKey, keepChat2Draft, migrateComposerKey, recordSentMessage, renderAttached, renderChat2Attached,
  resetHistoryNav, sessionAttaches, stopChat2Dictation, updateChat2Palette, useChat2Draft, withAttachedFor,
  withMentions,
} from "./09-composer.js";
import { loadShelf, projBar, renderProjBar, saveTurn } from "./10-shelf.js";
import { refreshGit } from "./12-code.js";
import { hostLabel } from "./13-settings.js";

function noteChats(list) { setChatNames(new Set(list.filter((s) => s.chat).map((s) => s.name))); }

function fullStatusPart(p) {
  let m;
  const s = String(p || "").trim();
  if (!s) return "";
  if ((m = s.match(/^ctx\b(.*)$/i))) return `Context${m[1]}`;
  const withUsed = (tail) => /^\s*\d+%$/.test(tail) ? `${tail} used` : tail;
  if ((m = s.match(/^(\S+\s+)?5h\b(.*)$/i))) return `${m[1] || ""}5-hour${withUsed(m[2])}`;
  if ((m = s.match(/^(\S+\s+)?(?:wk|7d)\b(.*)$/i))) return `${m[1] || ""}Weekly${withUsed(m[2])}`;
  if ((m = s.match(/^(\S+\s+)?(\d+)d\b(.*)$/i))) return `${m[1] || ""}${m[2]}-day${withUsed(m[3])}`;
  if ((m = s.match(/^(\S+\s+)?(\d+)h\b(.*)$/i))) return `${m[1] || ""}${m[2]}-hour${withUsed(m[3])}`;
  if ((m = s.match(/^plan:\s*(.+)$/i))) return `Planner: ${m[1]}`;
  if ((m = s.match(/^exec:\s*(.+)$/i))) return `Executor: ${m[1]}`;
  if (/^med$/i.test(s)) return "Medium";
  return s;
}

const STATUS_DEFAULTS = ["model", "context", "limits", "cost", "mode", "other"];
const MODE_LABELS = {
  bypassPermissions: "Bypass permissions",
  bypass: "Bypass permissions",
  "danger-full-access": "Skip permissions",
  yolo: "Skip permissions",
  acceptEdits: "Accept edits",
  "accept-edits": "Accept edits",
  edits: "Accept edits",
  auto: "Auto",
  ask: "Ask",
  manual: "Ask",
  "on-request": "Ask",
  untrusted: "Ask all",
  "workspace-write": "Workspace write",
  "read-only": "Read-only",
  dontAsk: "Don't ask",
  build: "Build",
  plan: "Plan",
  default: "Ask",
};
const latestAgentLimits = new Map();
function limitBucketKey(sessName, model, limits) {
  const s = sessName && sessions.find((x) => x.name === sessName);
  const kind = s?.type || "";
  if (!kind) return "";
  if (kind === "agy") {
    if (limits?.some((x) => /^(?:gemini|claude|gpt)\s/i.test(x))) return "";
    const m = String(model || "").toLowerCase();
    if (/\b(?:claude|opus|sonnet|haiku|gpt)\b/.test(m)) return "agy:3p";
    if (/\b(?:gemini|orchestrator|neon|carbon|hydrogen|argon)\b/.test(m)) return "agy:gemini";
    return "";
  }
  if (kind === "claude" || kind === "codex") return kind;
  return "";
}
function syncLatestLimits(ev, sessName, model, limits) {
  const key = limitBucketKey(sessName, model, limits);
  if (!key) return { limits, updated: false, key: "" };
  const ts = Number(ev?.ts) || 0;
  const prev = latestAgentLimits.get(key);
  if (limits.length) {
    if (!prev || ts >= prev.ts) {
      const changed = !prev || ts > prev.ts || prev.limits.join("|") !== limits.join("|");
      latestAgentLimits.set(key, { ts, limits: [...limits] });
      return { limits, updated: changed, key };
    }
    if (prev.ts > ts) return { limits: [...prev.limits], updated: false, key };
  } else if (prev && prev.ts >= ts) {
    return { limits: [...prev.limits], updated: false, key };
  }
  return { limits, updated: false, key };
}
function classifyStatus(ev, sessName = attached) {
  const rawParts = ev.parts || [];
  const parts = rawParts.map((p, i) => i === 0 ? String(p || "") : fullStatusPart(p));
  const mode = MODE_LABELS[ev.mode] ?? (ev.mode || "");
  const out = { model: parts[0] || "", context: [], limits: [], cost: [], other: [], mode, folder: "", host: "", limitKey: "", limitsUpdated: false };
  for (const p of parts.slice(1)) {
    if (!p) continue;
    if (/^(?:ctx|context)\b/i.test(p)) out.context.push(p);
    else if (/^(?:\S+\s+)?(?:5h|5-hour|wk|7d|\d+-?(?:day|hour)|week|weekly|hour|limit)\b/i.test(p)) out.limits.push(p);
    else if (/^\$\d/.test(p)) out.cost.push(p);
    else out.other.push(p);
  }
  const synced = syncLatestLimits(ev, sessName, out.model, out.limits);
  out.limits = synced.limits;
  out.limitKey = synced.key;
  out.limitsUpdated = synced.updated;
  const s = sessName && sessions.find((x) => x.name === sessName);
  if (s) {
    out.host = s.host ? hostLabel(s.host) : "";
    const p = s.project || s.cwd || "";
    out.folder = p ? p.replace(/[\\/]+$/, "").split(/[\\/]/).pop() : "";
  }
  return out;
}
let lastStatusInfo = null, lastChat2StatusInfo = null;
const statusInfo = (v = null) => (v && v === chat2View ? lastChat2StatusInfo : lastStatusInfo);
function prettyModelLabel(raw) {
  if (!raw) return "Model";
  const s = String(raw).trim();
  if (!s) return "Model";
  // Strip provider prefix like "openai/" or "anthropic/" for compact button display
  const base = s.includes("/") ? s.split("/").pop() : s;
  if (/\s/.test(base) && /[A-Z]/.test(base)) return base;
  return base
    .replace(/[-_]+/g, " ")
    .replace(/\b(gpt)\b/gi, "GPT")
    .replace(/\b(o[1-9]\w*)\b/gi, (m) => m.toLowerCase())
    .replace(/\b(xhigh)\b/gi, "XHigh")
    .replace(/\b([a-z])/g, (m) => m.toUpperCase());
}
function parseContextPct(list) {
  for (const p of list || []) {
    let m;
    if ((m = p.match(/(?:ctx|context)\D*(\d+)%\s*left/i))) return Math.max(0, Math.min(100, 100 - +m[1]));
    if ((m = p.match(/(?:ctx|context)\D*(\d+)%/i))) return Math.max(0, Math.min(100, +m[1]));
  }
  return null;
}
function buildStatusItems(info) {
  const fmt = (prefs.statusfmt || "").trim();
  if (fmt) {
    const vals = {
      model: info.model, context: info.context.join(" · "), limits: info.limits.join(" · "),
      cost: info.cost.join(" · "), mode: info.mode, other: info.other.join(" · "),
      folder: info.folder, host: info.host,
    };
    const text = fmt.replace(/\{(model|context|limits|cost|mode|other|folder|host)\}/g, (_, k) => vals[k] || "")
      .replace(/(?:\s*[·|•\-–—/]\s*){2,}/g, " · ")
      .replace(/^\s*[·|•\-–—/]\s*|\s*[·|•\-–—/]\s*$/g, "")
      .replace(/\s{2,}/g, " ").trim();
    return text ? [{ text, cls: "" }] : [];
  }
  const enabled = Array.isArray(prefs.statusitems) ? prefs.statusitems : STATUS_DEFAULTS;
  const items = [];
  for (const k of enabled) {
    if (k === "model" && info.model) items.push({ text: info.model, cls: "model" });
    else if (k === "mode" && info.mode) items.push({ text: info.mode, cls: "mode" });
    else if ((k === "folder" || k === "host") && info[k]) items.push({ text: info[k], cls: "" });
    else if (Array.isArray(info[k])) {
      for (const v of info[k]) if (v) items.push({ text: v, cls: "" });
    }
  }
  return items;
}
function applyStatusButtons(info, { msgbar, ring, target }) {
  const EFFORT = /^(?:off|minimal|low|medium|high|xhigh|max)$/i;
  const effortIdx = info ? info.other.findIndex((p) => EFFORT.test(p)) : -1;
  // Claude's bar names the effort as the model label's last word ("Opus 5.5 xhigh", deck/bridge/claude.py redraw)
  const modelWords = (info?.model || "").trim().split(/\s+/);
  const isClaude = sessions.find((x) => x.name === target)?.type === "claude";
  const inModel = isClaude && effortIdx < 0 && modelWords.length > 1 && EFFORT.test(modelWords.at(-1)) ? modelWords.at(-1) : "";
  const effortVal = effortIdx >= 0 ? info.other[effortIdx] : inModel;
  const mBtn = msgbar?.querySelector('button[data-cmd="/model"]');
  if (mBtn) {
    mBtn.dataset.raw = info?.model || "";
    mBtn.textContent = prettyModelLabel(inModel ? modelWords.slice(0, -1).join(" ") : info?.model || "");
    mBtn.title = info?.model ? `Model: ${info.model}` : "Choose model";
  }
  const EFFORT_LABELS = { off: "Off", minimal: "Minimal", low: "Low", medium: "Medium", high: "High", xhigh: "Extra high", max: "Max" };
  const eBtn = msgbar?.querySelector('button[data-cmd="/effort"]');
  if (eBtn) {
    eBtn.dataset.raw = effortVal || "";
    eBtn.textContent = EFFORT_LABELS[effortVal.toLowerCase()] || (effortVal ? effortVal[0].toUpperCase() + effortVal.slice(1) : "Effort");
    eBtn.title = effortVal ? `Effort: ${eBtn.textContent}` : "Choose effort";
  }
  const modeBtn = msgbar?.querySelector('button[data-cmd="/mode"]');
  if (modeBtn) {
    modeBtn.textContent = info?.mode || "Mode";
    modeBtn.title = info?.mode ? `Permission mode: ${info.mode}` : "Choose permission mode";
  }
  if (ring) {
    const pct = parseContextPct(info?.context);
    const hasDetails = Boolean(info && (info.context.length || info.limits.length || info.cost.length || info.folder || info.host || info.other.some((v) => v !== effortVal)));
    ring.hidden = !hasDetails || prefs.statusbar === false;
    if (!ring.hidden) {
      const circ = 2 * Math.PI * 7.5;
      const fill = pct == null ? 0.08 : Math.max(0.04, pct / 100);
      const fg = ring.querySelector(".sring-fg");
      if (fg) {
        fg.style.strokeDasharray = `${circ.toFixed(2)}`;
        fg.style.strokeDashoffset = `${(circ * (1 - fill)).toFixed(2)}`;
      }
      ring.classList.toggle("warn", pct != null && pct >= 70 && pct < 90);
      ring.classList.toggle("danger", pct != null && pct >= 90);
      const summary = [...(info.context || []), ...(info.limits || []), ...(info.cost || [])].join(" · ");
      ring.title = summary || "Context and usage";
    }
  }
}
function renderStatusBar(ev) {
  const bar = $("#agentbar");
  const info = ev ? classifyStatus(ev) : null;
  lastStatusInfo = info;
  bar.dataset.model = info?.model || "";
  applyStatusButtons(info, { msgbar: $("#msgbar"), ring: $("#statusring"), target: attached });
  if (!info || prefs.statusbar === false) {
    bar.hidden = true;
    return placeHarness();
  }
  const items = buildStatusItems(info);
  bar.hidden = !items.length;
  bar.replaceChildren(...items.map((x) => h("span", { class: `fpart${x.cls ? ` ${x.cls}` : ""}` }, x.text)));
  placeHarness();
}
function refreshStatusBar() {
  const v = chatShown();
  if (v?.lastStatus) renderStatusBar(v.lastStatus);
  else if (prefs.statusbar === false) { $("#agentbar").hidden = true; }
  if (typeof renderChat2Status === "function" && typeof chat2View !== "undefined" && chat2View) {
    renderChat2Status(chat2View.lastStatus || null);
  }
}

const chatCache = new Map(), CHAT_KEEP = 4;
let chatShell = false;
let chat2View = null, chat2Name = "", swappingChats = false;
const CHAT2_OPEN_KEY = "deck-chat2-open", CHAT2_SESS_KEY = "deck-chat2-session";
function cancelChatScroll(box) {
  if (box._scrollRaf) { cancelAnimationFrame(box._scrollRaf); box._scrollRaf = 0; }
  box._scrollTarget = null;
}
function chatToEnd(box, frames = 3) {
  cancelChatScroll(box);
  box.scrollTop = box.scrollHeight;
  const top = box.scrollTop;
  box._scrollTarget = top;
  if (frames) box._scrollRaf = requestAnimationFrame(() => {
    box._scrollRaf = 0;
    if (box._scrollTarget == null || Math.abs(box.scrollTop - box._scrollTarget) > 2) return;
    if (box.scrollHeight - box.scrollTop - box.clientHeight > 2) chatToEnd(box, frames - 1);
  });
}
let stackEl = null;
const chatStack = () => stackEl ||= h("div", { id: "chatstack" });
// Scrolled well above a chat's end: a button over the end that goes back to the newest message.
let latestEl = null, latestEl2 = null;
const toLatest = () => latestEl ||= h("button", { type: "button", class: "tolatest", hidden: "", "aria-label": "Go to the newest message",
  title: "Go to the newest message", onclick: () => { if (chatView) chatToEnd(chatView.box); } }, "↓");
const toLatest2 = () => latestEl2 ||= h("button", { type: "button", class: "tolatest", hidden: "", "aria-label": "Go to the newest message",
  title: "Go to the newest message", onclick: () => { if (chat2View) chatToEnd(chat2View.box); } }, "↓");
function syncToLatest() {
  const b = chatView?.box;
  toLatest().hidden = !b || b.scrollHeight - b.scrollTop - b.clientHeight < 120;
}
function syncToLatest2() {
  const b = chat2View?.box;
  toLatest2().hidden = !b || b.scrollHeight - b.scrollTop - b.clientHeight < 120;
}
function parkChat() {
  const v = chatView;
  v.atEnd = v.box.scrollHeight - v.box.scrollTop - v.box.clientHeight < 60;
  v.scroll = v.box.scrollTop;
  v.box._atEnd = v.atEnd;
  v.box.classList.add("parked"); v.status.remove(); v.stepsEl.remove(); v.btwEl.remove();
  setChatView(null);
}
function closeChatRecord(v) {
  clearTimeout(v.copyTimer);
  clearTimeout(v.reconnectTimer);
  if (v.socket) { v.socket.onclose = null; v.socket.close(); v.socket = null; }
  v.box.remove();
  v.stepsEl.remove();
  v.btwEl.remove();
}
function evictChat(name) {
  if (chat2Name === name) {
    detachChat2();
    chat2Name = "";
  }
  const v = chatCache.get(name);
  if (!v) return;
  closeChatRecord(v);
  chatCache.delete(name);
  sessionAttaches.delete(name);
  if (chat2On) syncChat2Picker();
}
function chatViewFor(name) {
  let v = chatCache.get(name);
  if (!v) {
    const box = h("div", { class: "chatlog" });
    for (const ev of ["wheel", "touchstart"]) box.addEventListener(ev, () => cancelChatScroll(box), { passive: true });
    box._atEnd = true; box._w = box._h = 0;
    box.addEventListener("scroll", () => {
      if (box.classList.contains("parked")) return; // a hidden chat's position is not the reader's
      // a size change moves the scroll position before the observer below hears of it: that is not the reader leaving the end
      if (box.clientWidth === box._w && box.clientHeight === box._h) box._atEnd = box.scrollHeight - box.scrollTop - box.clientHeight < 60;
      if (chatView?.box === box) syncToLatest();
      if (chat2View?.box === box) syncToLatest2();
    }, { passive: true });
    // the pointer on a reply shows that reply's controls (style.css .cturnacts.hot); the gap between two parts changes nothing
    const cool = () => { box._hot = ""; box.querySelector(":scope > .cturnacts.hot")?.classList.remove("hot"); };
    box.addEventListener("pointerover", (e) => {
      const part = e.target.closest?.(".chatlog > *");
      if (!part) return;
      const n = part.dataset.turn || part.dataset.acts || part.dataset.for || "";
      if (n === box._hot) return;
      cool();
      box._hot = n;
      if (n) box.querySelector(`:scope > .cturnacts[data-acts="${n}"]`)?.classList.add("hot");
    });
    box.addEventListener("pointerleave", cool);
    // the pane changed size (a view opened beside the chat, the message box grew, a phone's keyboard): a chat at its end stays there
    if (typeof ResizeObserver === "function") {
      new ResizeObserver(() => {
        const first = !box._w; // the opening report is not a change
        box._w = box.clientWidth; box._h = box.clientHeight;
        if (!first && box._atEnd && (chatView?.box === box || chat2View?.box === box) && !box.classList.contains("parked")) chatToEnd(box);
      }).observe(box);
    }
    const status = h("div", { class: "chatstatus", hidden: "" }, h("span", { class: "chatspin" }, h("i", { class: "dot", "aria-hidden": "true" }), h("span", { class: "spintext" }, "Working…")),
      h("button", { type: "button", onclick: () => {
        if (v.socket?.readyState !== 1) return toast("Chat not connected yet");
        v.socket.send(JSON.stringify({ t: "abort" }));
      } }, "Stop"));
    const stepsEl = h("div", { class: "chatsteps", hidden: "" });
    const btwEl = h("div", { class: "chatbtw", hidden: "", role: "region", "aria-label": "Side question" });
    v = { name, box, status, stepsEl, btwEl, steps: [], stepsShut: true, stepsExpanded: false,
      btws: [], btwIdx: -1, orchestrator: false, userHistory: [],
      msgs: new Map(), tools: new Map(), outbox: [], pendingStart: null, socket: null, scroll: 0, atEnd: true };
    deckContextBlock(v);
  }
  chatCache.delete(name); chatCache.set(name, v);
  for (const [n, old] of chatCache) {
    if (chatCache.size <= CHAT_KEEP) break;
    if (old === chatView || old === chat2View) continue;
    closeChatRecord(old);
    chatCache.delete(n);
  }
  return v;
}

function attachChat(name) {
  if (term) detach();
  const prevLeft = chatView?.name || "";
  if (chatView?.name !== name) {
    if (chat2On && chat2Name === name) {
      detachChat2();
      chat2Name = "";
    }
    if (chatView) parkChat();
    else if (ws) { ws.onclose = null; ws.close(); }
    const v = chatViewFor(name);
    setChatView(v);
    setWs(v.socket?.readyState < 2 ? v.socket : null);
    chatShell = true;
    $("#term").classList.add("chat");
    const t = $("#term"), stack = chatStack(), keep = new Set([...chatCache.values()].filter((x) => x !== chat2View).map((x) => x.box));
    if (stack.parentNode !== t || t.firstElementChild !== stack) t.prepend(stack);
    for (const el of [...t.children]) if (![stack, v.status, v.stepsEl, v.btwEl, $(".keybar"), $("#say"), $("#agentbar"), projBar].includes(el)) el.remove();
    if (projBar.parentNode !== t) t.append(projBar);
    for (const el of [...stack.children]) if (!keep.has(el) && el !== latestEl) el.remove();
    if (toLatest().parentNode !== stack) stack.append(toLatest());
    for (const box of keep) if (box.parentNode !== stack) stack.append(box);
    if (v.status.previousElementSibling !== stack) stack.after(v.status);
    if (v.stepsEl.previousElementSibling !== v.status) v.status.after(v.stepsEl);
    if (v.btwEl.previousElementSibling !== v.stepsEl) v.stepsEl.after(v.btwEl);
    if (v.btwEl.nextElementSibling !== $(".keybar")) v.btwEl.after($(".keybar"), $("#say"));
    for (const box of keep) box.classList.toggle("parked", box !== v.box);
    if (v.lastStatus) chatEvent(v.lastStatus);
    else $("#agentbar").hidden = true;
    $("#say")?.classList.toggle("working", !!v.working);
    const sb = $("#stopbtn"); if (sb) sb.hidden = !v.working;
    renderLiveSteps(v);
    renderBtw(v);
    renderAttached();
    $("#say").hidden = false;
    placeHarness();
    loadShelf();
    renderProjBar();
    refreshBars(false);
    const restore = () => { if (v.atEnd && prefs.chatjump !== false) chatToEnd(v.box); else v.box.scrollTop = v.scroll; };
    restore();
    syncToLatest();
    requestAnimationFrame(() => { if (chatView === v) restore(); });
    if (chat2On && !swappingChats && !chat2Name && prevLeft && prevLeft !== name && !isDraft(prevLeft) && sessions.some((s) => s.name === prevLeft && s.chat)) {
      attachChat2(prevLeft);
    } else if (chat2On) {
      syncChat2Picker();
    }
  }
  connectChat(name);
}

// ---- chats kept on this device ----
const chatStore = (() => {
  let db = null;
  const open = () => db ||= new Promise((ok, fail) => {
    const r = indexedDB.open("deck-chats", 1);
    r.onupgradeneeded = () => r.result.createObjectStore("chats");
    r.onsuccess = () => ok(r.result); r.onerror = () => { db = null; fail(r.error); };
  });
  const run = async (mode, fn) => {
    const d = await open();
    return new Promise((ok, fail) => {
      const t = d.transaction("chats", mode), req = fn(t.objectStore("chats"));
      t.oncomplete = () => ok(req?.result); t.onerror = () => fail(t.error);
    });
  };
  return {
    get: (k) => run("readonly", (s) => s.get(k)).catch(() => null),
    put: (k, v) => run("readwrite", (s) => s.put(v, k)).catch(() => {}),
    del: (k) => run("readwrite", (s) => s.delete(k)).catch(() => {}),
    keys: () => run("readonly", (s) => s.getAllKeys()).catch(() => []),
  };
})();
const CHAT_COPY_MAX = 25 * 1024 * 1024;
const isClear = (batch) => /^\[\{"t":\s*"clear"/.test(batch);
const joinBatches = (bs) => `[${bs.map((b) => b.slice(1, -1)).filter((b) => b.trim()).join(",")}]`;
function keepChat(v, batch) {
  if (isClear(batch)) { v.copy = []; v.copySize = 0; }
  if (!v.copy) return;
  v.copy.push(batch); v.copySize += batch.length;
  clearTimeout(v.copyTimer);
  v.copyTimer = setTimeout(() => {
    if (v.copySize > CHAT_COPY_MAX) { chatStore.del(v.name); v.copy = null; return; }
    if (v.copy.length > 1) v.copy = [joinBatches(v.copy)];
    chatStore.put(v.name, { log: v.log, seen: v.seen, batches: v.copy, at: Date.now() });
  }, 1500);
}
async function restoreChat(v) {
  const rec = await chatStore.get(v.name);
  if (!rec?.batches?.length || v.log || !isClear(rec.batches[0])) return;
  const shown = chatView;
  setChatView(v);
  try { drawChatBatch(joinBatches(rec.batches), v === shown); } finally { setChatView(shown); }
  v.copy = [joinBatches(rec.batches)]; v.copySize = v.copy[0].length;
}
let copiesPruned = 0;
async function pruneChatCopies() {
  if (Date.now() - copiesPruned < 60000 || !hostsSeen.length) return;
  copiesPruned = Date.now();
  const live = new Set(sessions.map((s) => s.name)), answered = new Set(hostsSeen.filter((x) => x.online === true).map((x) => x.name));
  for (const k of await chatStore.keys()) if (answered.has(hostOf(k)) && !live.has(k)) chatStore.del(k);
}

function renderDraftStatus(name) {
  const d = getDraft(name);
  if (!d) return;
  const v = chatCache.get(name);
  const label = d.model || AGENT_NAME[d.type] || d.type;
  const ev = { t: "status", parts: [label, ...(d.effort ? [d.effort] : [])],
    ...(d.type && d.type !== "pi" ? { mode: prefs.yolo ? "yolo" : "ask" } : {}) };
  if (v) v.lastStatus = ev;
  if (chatView && chatView.name === name) renderStatusBar(ev);
  if (chat2View && chat2View.name === name) renderChat2Status(ev);
}
function showOptimisticSending(v, text) {
  if (!v || !text || text.trim().startsWith("/")) return null;
  const [said, rest] = splitAttached(stripMentionNote(text));
  const el = h("div", { class: "cmsg user cqueued csending", "data-local": "1", "data-raw": text },
    h("span", {}, said), attachedFold(rest),
    h("div", { class: "qacts" }, h("span", { class: "qnote" }, "Sending…")));
  v.box.append(el);
  if (chatView === v || chat2View === v) chatToEnd(v.box);
  return el;
}
function setOptimisticWorking(v, on) {
  if (!v) return;
  v.working = !!on;
  v.status.hidden = !v.working;
  if (v === chatShown()) {
    $("#say")?.classList.toggle("working", v.working);
    const sb = $("#stopbtn"); if (sb) sb.hidden = !v.working;
  }
  if (v === chat2View) syncChat2Working(v);
}
function flushChatOutbox(v) {
  if (!v?.outbox?.length || v.socket?.readyState !== 1) return;
  while (v.outbox.length && v.socket?.readyState === 1) {
    v.socket.send(JSON.stringify(v.outbox.shift()));
  }
}
function queueChatPayload(v, payload) {
  if (!v) return false;
  if (v.socket?.readyState === 1) {
    v.socket.send(JSON.stringify(payload));
    return true;
  }
  const s = sessions.find((x) => x.name === v.name);
  if (s?.offline) return false;
  (v.outbox ||= []).push(payload);
  if (payload.t === "say" && payload.d) showOptimisticSending(v, payload.d);
  if (!isDraft(v.name)) connectChat(v.name);
  return true;
}
function migrateDraftChat(draftName, realFull, row) {
  const v = chatCache.get(draftName);
  if (v) {
    chatCache.delete(draftName);
    v.name = realFull;
    v.restored = true;
    chatCache.set(realFull, v);
  }
  const wasAttached = attached === draftName;
  const wasRight = chat2Name === draftName || (v && chat2View === v);
  if (wasAttached) {
    setAttached(realFull);
    saveState({ [sessionKey()]: realFull });
  }
  if (wasRight) {
    chat2Name = realFull;
    saveChat2State();
  }
  migrateComposerKey(draftName, realFull);
  if (row) {
    dropDraft(draftName, false);
    upsertSession(row, hostOf(realFull));
  } else {
    dropDraft(draftName);
  }
  if (wasAttached || wasRight || v?.outbox?.length) connectChat(realFull);
  if (wasRight) syncChat2Picker();
  return v;
}
function connectChat(name) {
  const v = chatCache.get(name);
  if (!v || v.restoring || (v.socket && v.socket.readyState < 2)) return;
  if (isDraft(name)) {
    v.restored = true;
    renderDraftStatus(name);
    return;
  }
  if (!v.restored) {
    v.restored = true;
    v.restoring = true;
    restoreChat(v).catch(() => {}).finally(() => {
      v.restoring = false;
      if (chatCache.get(name) === v) connectChat(name);
    });
    return;
  }
  if (v === chatView) clearTimeout(reconnectTimer);
  else clearTimeout(v.reconnectTimer);
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const more = v.log ? `&log=${v.log}&from=${v.seen}` : "";
  const socket = new WebSocket(`${proto}://${location.host}${wsPath(name)}?mode=chat${more}`);
  v.socket = socket;
  if (chatView === v) setWs(socket);
  socket.onopen = () => {
    if (v.socket !== socket) return;
    flushChatOutbox(v);
  };
  socket.onmessage = (e) => {
    if (v.socket !== socket) return;
    const shown = chatView;
    setChatView(v);
    try { drawChatBatch(e.data, v === shown || v === chat2View); } finally { setChatView(shown); }
    keepChat(v, e.data);
  };
  socket.onclose = () => {
    if (v.socket !== socket) return;
    v.socket = null;
    if (ws === socket) setWs(null);
    if (chatView === v && view === "term" && attached === name && document.visibilityState === "visible") {
      setReconnectTimer(setTimeout(() => restoreTerminal(), 1500));
    } else if (chat2View === v && chat2On && view === "term" && document.visibilityState === "visible") {
      clearTimeout(v.reconnectTimer);
      v.reconnectTimer = setTimeout(() => { if (chat2View === v && chat2On) connectChat(name); }, 1500);
    }
  };
}

function drawChatBatch(data, shown) {
  const b = chatView.box, stick = b.scrollHeight - b.scrollTop - b.clientHeight < 60;
  const evs = JSON.parse(data), last = new Map();
  evs.forEach((ev, i) => { if (ev.t === "msg") last.set(ev.m, i); });
  const v = chatView;
  for (const ev of evs) { if (ev.t === "clear" && ev.log) { v.log = ev.log; v.seen = 0; } v.seen = (v.seen || 0) + 1; }
  chatBatch = true;
  liveDirty = new Set();
  try {
    evs.forEach((ev, i) => chatEvent(ev.t === "msg" && last.get(ev.m) !== i ? { t: "msg", m: ev.m } : ev));
    for (const blk of liveDirty) if (blk.isConnected) renderLiveProse(blk);
  } finally { chatBatch = false; liveDirty = null; }
  if (evs.some((ev) => ev.t === "btw" || ev.t === "btw_delta" || ev.t === "btw_dismiss" || ev.t === "clear")) renderBtw(v);
  foldOldSteps(b);
  if (!shown) return;
  if (evs.length > 20 || evs.some((ev) => ev.t === "clear")) refreshBars(true, v);
  else if (v.turn) turnBar(v.turn, v);
  if (stick) chatToEnd(b);
  if (typeof chat2View !== "undefined" && v === chat2View) syncToLatest2();
}

const chatShown = () => (chatShell && $("#term").contains(chatView?.box) && !chatView.box.classList.contains("parked") ? chatView : null);

function chatMsg(m) {
  let el = chatView.msgs.get(m);
  if (!el) {
    el = h("div", { class: "cmsg agent" });
    chatView.msgs.set(m, el);
    chatView.box.append(el);
  }
  return el;
}

const TOOL_KEYS = ["command", "CommandLine", "pattern", "Query", "path", "file_path", "Path", "TargetFile", "SearchPath", "DirectoryPath", "url", "Url", "query", "Prompt", "Message"];
const toolKey = (args) => TOOL_KEYS.find((k) => typeof args[k] === "string" && args[k].trim());
function toolArg(args) {
  const k = toolKey(args);
  if (k) return args[k];
  if (Array.isArray(args.todos)) return `${args.todos.length} items`;
  const s = Object.entries(args).find(([key, v]) => key !== "description" && key !== "toolSummary" && typeof v === "string" && v.trim());
  return s ? s[1] : JSON.stringify(args);
}

const OLD_KEYS = ["old_string", "oldText", "old_str", "Target"], NEW_KEYS = ["new_string", "newText", "new_str", "Replacement"];
const editList = (args) => Array.isArray(args.edits) ? args.edits : Array.isArray(args.Edits) ? args.Edits : null;
function toolBody(args) {
  const out = [], hide = new Set(["description", "toolSummary", "WaitMsBeforeAsync", "BypassSandbox", "IsDaemon", "Overwrite", "Append", "ArtifactMetadata", "edits", "Edits", "replace_all", ...OLD_KEYS, ...NEW_KEYS]);
  const pick = (o, keys) => o && typeof o === "object" ? keys.map((k) => o[k]).find((v) => typeof v === "string") : undefined;
  const cmd = typeof args.command === "string" ? args.command : typeof args.CommandLine === "string" ? args.CommandLine : "";
  if (cmd) { out.push(h("pre", { class: "ccmd" }, cmd)); hide.add("command"); hide.add("CommandLine"); }
  const edits = (editList(args) || [args]).filter((e) => pick(e, OLD_KEYS) !== undefined && pick(e, NEW_KEYS) !== undefined);
  for (const e of edits) out.push(diffPre(lineDiff(pick(e, OLD_KEYS), pick(e, NEW_KEYS))));
  const content = typeof args.content === "string" ? args.content : typeof args.Content === "string" ? args.Content : null;
  if (!edits.length && content !== null) { out.push(h("pre", {}, content)); hide.add("content"); hide.add("Content"); }
  const main = toolKey(args);
  for (const [k, v] of Object.entries(args)) {
    if (hide.has(k) || k === main) continue;
    const s = typeof v === "string" ? v : JSON.stringify(v, null, 2);
    out.push(s.includes("\n") ? h("div", { class: "ckv" }, h("span", {}, k), h("pre", {}, s)) : h("div", { class: "ckv" }, h("span", {}, k), " ", s));
  }
  return out;
}
function notesChange(args) {
  const name = prefs.notesname;
  if (!name) return false;
  const has = (s) => s.split(/[\\/\s"';&|]+/).includes(name);
  const path = ["file_path", "path", "Path", "notebook_path"].map((k) => args[k]).find((v) => typeof v === "string");
  const writes = Boolean(editList(args)) || ["content", "Content", "new_source", ...NEW_KEYS].some((k) => typeof args[k] === "string");
  if (path && writes) return has(path);
  const cmd = typeof args.command === "string" ? args.command : typeof args.CommandLine === "string" ? args.CommandLine : "";
  return Boolean(cmd && has(cmd) && /\bgit\b[^\n]*\bcommit\b|apply_patch|\*\*\* (Update|Add) File/.test(cmd));
}
function lineDiff(a, b) {
  const x = a ? a.split("\n") : [], y = b ? b.split("\n") : [];
  let p = 0, s = 0;
  while (p < x.length && p < y.length && x[p] === y[p]) p++;
  while (s < x.length - p && s < y.length - p && x[x.length - 1 - s] === y[y.length - 1 - s]) s++;
  const xm = x.slice(p, x.length - s), ym = y.slice(p, y.length - s), mid = [];
  if (xm.length * ym.length <= 40000) {
    const L = Array.from({ length: xm.length + 1 }, () => new Uint16Array(ym.length + 1));
    for (let i = xm.length - 1; i >= 0; i--) for (let j = ym.length - 1; j >= 0; j--)
      L[i][j] = xm[i] === ym[j] ? L[i + 1][j + 1] + 1 : Math.max(L[i + 1][j], L[i][j + 1]);
    let i = 0, j = 0;
    while (i < xm.length || j < ym.length) {
      if (i < xm.length && j < ym.length && xm[i] === ym[j]) { mid.push([" ", xm[i]]); i++; j++; }
      else if (i < xm.length && (j === ym.length || L[i + 1][j] >= L[i][j + 1])) mid.push(["-", xm[i++]]);
      else mid.push(["+", ym[j++]]);
    }
  } else mid.push(...xm.map((l) => ["-", l]), ...ym.map((l) => ["+", l]));
  const ctx = (ls) => ls.map((l) => [" ", l]);
  return [...(p > 2 ? [["@", "…"]] : []), ...ctx(x.slice(Math.max(0, p - 2), p)), ...mid,
    ...ctx(x.slice(x.length - s, x.length - s + 2)), ...(s > 2 ? [["@", "…"]] : [])];
}
const DIFF_CLASS = { "+": "dadd", "-": "ddel", "@": "dhunk", " ": "" };
const diffPre = (lines, pre = h("pre", { class: "cdiff" })) => {
  pre.replaceChildren(...lines.map(([sign, l]) => h("span", { class: DIFF_CLASS[sign] }, l || " ")));
  return pre;
};
function setToolOut(pre, text) {
  pre.dataset.raw = text;
  if (pre.parentElement?.matches(".csent")) pre.parentElement.classList.toggle("unsent", !/\bsent to \S/.test(text));
  if (!/^(@@ |diff --git |\+\+\+ )/m.test(text)) { pre.classList.remove("cdiff"); pre.textContent = text; return; }
  pre.classList.add("cdiff");
  diffPre(text.replace(/\n$/, "").split("\n").map((l) =>
    [/^(\+\+\+|---|diff |index )/.test(l) ? "@" : l[0] === "+" || l[0] === "-" ? l[0] : l.startsWith("@@") ? "@" : " ", l]), pre);
}

function chatFile(b) {
  const size = b.size >= 1e6 ? ` (${(b.size / 1e6).toFixed(1)} MB)` : b.size ? ` (${Math.ceil(b.size / 1e3)} kB)` : "";
  if (!b.file) return h("div", { class: `cfile${b.err ? " err" : ""}` }, `${b.name}${size}: ${b.err || "fetching…"}`);
  const url = route(`/api/sessions/${encodeURIComponent(chatView.name)}/media/${encodeURIComponent(b.file)}`);
  if (/\.(png|jpe?g|gif|webp|avif|bmp)$/i.test(b.file)) {
    return h("a", { class: "cfile", href: url, target: "_blank", rel: "noopener" }, h("img", { src: url, alt: b.name, loading: "lazy" }));
  }
  const play = /^(audio|video)\//.exec(b.mime)?.[1];
  if (play) return h(play, { class: "cfile", src: url, controls: "", preload: "metadata", title: b.name });
  return h("a", { class: "cfile", href: url, download: b.name }, `⤓ ${b.name}${size}`);
}
function thinkBlock(text) {
  return prefs.thinkopen
    ? h("div", { class: "cthink" }, h("span", { class: "cthinkhd" }, "Thinking"), h("div", {}, text))
    : h("details", { class: "cthink" }, h("summary", {}, "Thinking"), h("div", {}, text));
}
const STEP_ICON = { done: "✓", in_progress: "●", pending: "○", skipped: "⊘", failed: "✕" };
function stepsCounts(items) {
  let done = 0, skipped = 0, failed = 0, active = null;
  for (const s of items) {
    if (s.status === "done") done++;
    else if (s.status === "skipped") skipped++;
    else if (s.status === "failed") failed++;
    else if (s.status === "in_progress" && !active) active = s.title;
  }
  const finished = done + skipped + failed;
  const parts = [`${done}/${items.length} steps`];
  if (skipped) parts.push(`${skipped} skipped`);
  if (failed) parts.push(`${failed} failed`);
  return { done, skipped, failed, finished, total: items.length, allDone: finished === items.length, active, label: parts.join(" · ") };
}
function stepRow(s) {
  return h("li", { class: `cstep st-${s.status}` },
    h("span", { class: "cstepic", "aria-hidden": "true" }, STEP_ICON[s.status] || "○"),
    h("span", { class: "csteptxt" }, s.title));
}
function stepsWidget(items, { open = true } = {}) {
  const info = stepsCounts(items);
  const pct = info.total ? Math.round((100 * info.finished) / info.total) : 0;
  return h("details", { class: `csteps${info.allDone ? " alldone" : ""}`, ...(open ? { open: "" } : {}) },
    h("summary", { onclick: (e) => { e.currentTarget.parentNode._user = true; } }, // opened or shut by hand: foldOldSteps leaves it
      h("span", { class: "cstepshd" }, info.label),
      info.active ? h("span", { class: "cstepsnow" }, info.active) : "",
      h("span", { class: "cstepsbar", "aria-hidden": "true" }, h("i", { style: `width:${pct}%` }))),
    h("ol", { class: "cstepslist" }, ...items.map(stepRow)));
}
function renderLiveSteps(v) {
  if (!v?.stepsEl) return;
  const items = v.steps || [];
  if (!items.length) { v.stepsEl.hidden = true; v.stepsEl.replaceChildren(); return; }
  const info = stepsCounts(items);
  // Auto-hide once every step finishes and the turn settles (the inline card stays in the chat history).
  if (info.allDone && !v.working) { v.stepsEl.hidden = true; return; }
  v.stepsEl.hidden = false;
  const pct = Math.round((100 * info.finished) / info.total);
  const head = h("button", { type: "button", class: "chatstepshd", "aria-expanded": String(!v.stepsShut),
    title: v.stepsShut ? "Show the steps" : "Hide the steps", onclick: () => {
    v.stepsShut = !v.stepsShut;
    renderLiveSteps(v);
  } },
    h("span", { class: "cstepshd" }, info.label),
    info.active ? h("span", { class: "cstepsnow" }, info.active) : "",
    h("span", { class: "cstepsbar", "aria-hidden": "true" }, h("i", { style: `width:${pct}%` })),
    h("span", { class: "cstepschev", "aria-hidden": "true" }, v.stepsShut ? "▸" : "▾"));
  if (v.stepsShut) { v.stepsEl.replaceChildren(head); return; }
  const maxShow = 7;
  let start = 0, end = items.length;
  if (!v.stepsExpanded && items.length > maxShow) {
    const focus = items.findIndex((s) => s.status === "in_progress");
    const pivot = focus >= 0 ? focus : items.findIndex((s) => s.status === "pending");
    const center = pivot >= 0 ? pivot : items.length - 1;
    start = Math.max(0, Math.min(items.length - maxShow, center - 2));
    end = start + maxShow;
  }
  const rows = [];
  if (start > 0) rows.push(h("li", { class: "cstepmore" }, h("button", { type: "button", onclick: () => { v.stepsExpanded = true; renderLiveSteps(v); } }, `⋮ ${start} earlier`)));
  for (const s of items.slice(start, end)) rows.push(stepRow(s));
  if (end < items.length) rows.push(h("li", { class: "cstepmore" }, h("button", { type: "button", onclick: () => { v.stepsExpanded = true; renderLiveSteps(v); } }, `⋮ ${items.length - end} more`)));
  v.stepsEl.replaceChildren(head, h("ol", { class: "cstepslist" }, ...rows));
}
// Only the chat's newest checklist stays open, and only until its steps are all done: the others fold to their
// one-line summary (a click opens one again).
function foldOldSteps(box) {
  const cards = [...box.querySelectorAll("details.csteps")];
  cards.forEach((c, i) => { if (!c._user && (i < cards.length - 1 || c.classList.contains("alldone"))) c.open = false; });
}
function syncMsgClass(el) {
  const hasProse = !!el.querySelector(".cprose");
  const hasSteps = !!el.querySelector(".ctool, .cthink, .csteps");
  el.classList.toggle("has-prose", hasProse);
  el.classList.toggle("only-steps", !hasProse && hasSteps);
}
function mergeConsecutiveThinks(blocks) {
  const out = [];
  for (const b of blocks) {
    const prev = out[out.length - 1];
    if (b?.kind === "think" && prev?.kind === "think") {
      const a = prev.text || "", c = b.text || "";
      out[out.length - 1] = { ...prev, text: a && c ? `${a}\n\n${c}` : (a || c) };
    } else {
      out.push(b);
    }
  }
  return out;
}
function chatBlock(b) {
  if (b.kind === "text") { const el = h("div", { class: "cprose" }); el.innerHTML = chatMarkdown(b.text); return el; }
  if (b.kind === "think") return thinkBlock(b.text);
  if (b.kind === "file") return chatFile(b);
  if (b.kind === "steps") return stepsWidget(Array.isArray(b.items) ? b.items : [], { open: true });
  const args = b.args || {};
  const isCmd = typeof args.command === "string" || typeof args.CommandLine === "string";
  const desc = isCmd ? ((typeof args.description === "string" && args.description.trim())
    || (typeof args.toolSummary === "string" && args.toolSummary.trim()) || "") : "";
  const sent = sentTo(args, hostOf(chatView.name));
  const el = sent ? h("div", { class: "csent" }, peerLine("To", sent.to), h("span", {}, sent.text || "(message in the command)"),
    h("pre", { class: "cout" }))
    : h("details", { class: "ctool" }, h("summary", {}, h("b", {}, b.name), " ",
      h("span", { class: desc ? "carg cmd" : "carg" }, toolArg(args)), desc ? h("span", { class: "cdesc" }, desc) : ""),
      ...toolBody(args), h("pre", { class: "cout" }));
  if (!sent && notesChange(args)) { el.classList.add("cnotes"); el.open = !!prefs.notesopen; }
  const old = chatView.tools.get(b.id);
  if (old) {
    const o = old.querySelector(".cout");
    if (o) setToolOut(el.querySelector(".cout"), o.dataset.raw ?? o.textContent);
    el.className = old.className; el.open = old.open;
  } else if (chatView.outs?.has(b.id)) {
    const done = chatView.outs.get(b.id);
    chatView.outs.delete(b.id);
    setToolOut(el.querySelector(".cout"), done.out || "(no output)");
    el.classList.toggle("err", !!done.err);
  }
  chatView.tools.set(b.id, el);
  return el;
}

function askDone(card, choice, how) {
  const row = card?.lastElementChild;
  if (!row?.querySelector("button, input.cother")) return;
  row.replaceWith(h("div", { class: "cdone" }, choice ? `→ ${choice.trim()}` : how || "Answered"));
}
function clearChatFailure(v) {
  if (v.failure) {
    v.failure.querySelector("button").disabled = true;
    v.failure.querySelector("button").textContent = "Earlier error";
    v.failure = null;
  }
}
function syncChatFailure(v) {
  if (!v.failure) return;
  const retry = v.failure.querySelector("button");
  if (retry.requested) return;
  retry.disabled = !!v.working;
  retry.textContent = v.working ? "Agent still working…" : "Try again";
  v.failure.querySelector("span").textContent = v.working
    ? "Stop the agent before trying again or choosing another model."
    : "Try again or choose another model below.";
}
function chatFailure(v, text) {
  const retry = h("button", { type: "button", title: "Ask the agent to continue from where it stopped", onclick: () => {
    if (v.failure !== card || v.working || retry.disabled) return;
    if (v.socket?.readyState !== 1) { toast("Chat disconnected. Reconnecting…"); connectChat(v.name); return; }
    v.socket.send(JSON.stringify({ t: "say", d: "Please continue from where you stopped.", via: VIA }));
    retry.requested = true; retry.disabled = true; retry.textContent = "Retry requested…";
  } }, "Try again");
  const card = h("div", { class: "cfailure", role: "alert" },
    h("strong", {}, "Agent request failed"), h("div", { class: "cfailuretext" }, text),
    h("div", { class: "cfailureacts" }, retry,
      h("span", {}, "Try again or choose another model below.")));
  if (v.failure?.isConnected) v.failure.replaceWith(card);
  else v.box.append(card);
  v.failure = card;
  syncChatFailure(v);
}
function renderLiveProse(blk) {
  const openFolds = new Set([...blk.querySelectorAll("details.cfold[open] > summary")].map((s) => s.textContent));
  blk.innerHTML = chatMarkdown(blk._raw || "", { live: true });
  if (openFolds.size) blk.querySelectorAll("details.cfold").forEach((d) => {
    if (openFolds.has(d.querySelector("summary")?.textContent)) d.open = true;
  });
}
function renderBtw(v) {
  const el = v?.btwEl;
  if (!el) return;
  const idx = v.btwIdx;
  const item = idx >= 0 && idx < v.btws.length ? v.btws[idx] : null;
  if (!item || item.dismissed) {
    el.hidden = true;
    el.replaceChildren();
    return;
  }
  const working = item.status === "working";
  const isErr = item.status === "error";
  el.classList.toggle("working", working);
  el.classList.toggle("err", isErr);
  const nav = v.btws.length > 1 ? [
    h("span", { class: "btwnav" },
      h("button", { type: "button", class: "btwnavbtn", disabled: idx <= 0 ? "" : null, "aria-label": "Previous side question",
        onclick: () => { v.btwIdx = Math.max(0, idx - 1); v.btws[v.btwIdx].dismissed = false; renderBtw(v); } }, "‹"),
      h("span", { class: "btwcount" }, `${idx + 1}/${v.btws.length}`),
      h("button", { type: "button", class: "btwnavbtn", disabled: idx >= v.btws.length - 1 ? "" : null, "aria-label": "Next side question",
        onclick: () => { v.btwIdx = Math.min(v.btws.length - 1, idx + 1); v.btws[v.btwIdx].dismissed = false; renderBtw(v); } }, "›")),
  ] : [];
  const actBtn = working
    ? h("button", { type: "button", class: "btwact btwstop", onclick: () => {
        if (v.socket?.readyState === 1) v.socket.send(JSON.stringify({ t: "btw_abort", id: item.id }));
      } }, "Stop")
    : (item.text ? h("button", { type: "button", class: "btwact", onclick: async () => {
        try { await copyText(item.text); toast("Copied"); } catch { toast("Can't copy"); }
      } }, "Copy") : "");
  const closeBtn = h("button", { type: "button", class: "btwclose", "aria-label": "Dismiss side question", title: "Dismiss (Esc)",
    onclick: () => dismissBtw(v) }, "×");
  const head = h("div", { class: "btwhead" },
    h("span", { class: "btwtag" }, "/btw"),
    h("span", { class: "btwq", title: item.q }, item.q),
    h("span", { class: "btwacts" }, ...nav, actBtn, closeBtn));
  const body = h("div", { class: `btwbody${isErr ? " btwerr" : ""}` });
  if (item.text) {
    const prose = h("div", { class: `cprose${working ? " live" : ""}` });
    prose.innerHTML = chatMarkdown(item.text, { live: working });
    body.append(prose);
  } else if (working) {
    body.append(h("div", { class: "btwwait" }, h("i", { class: "dot", "aria-hidden": "true" }), h("span", {}, "Answering side question…")));
  }
  const prevScroll = el.querySelector(".btwbody");
  const stick = !prevScroll || prevScroll.scrollHeight - prevScroll.scrollTop - prevScroll.clientHeight < 36;
  const savedTop = prevScroll ? prevScroll.scrollTop : 0;
  el.replaceChildren(head, body);
  el.hidden = false;
  if (stick) body.scrollTop = body.scrollHeight;
  else body.scrollTop = savedTop;
}
function dismissBtw(v) {
  if (!v || v.btwIdx < 0 || v.btwIdx >= v.btws.length) return false;
  const item = v.btws[v.btwIdx];
  item.dismissed = true;
  v.btwIdx = -1;
  renderBtw(v);
  if (item?.id && v.socket?.readyState === 1) {
    v.socket.send(JSON.stringify({ t: "btw_dismiss", id: item.id }));
  }
  return true;
}
function reopenBtw(v) {
  if (!v?.btws?.length) return false;
  v.btwIdx = v.btws.length - 1;
  v.btws[v.btwIdx].dismissed = false;
  renderBtw(v);
  return true;
}
function hasOpenBtw() {
  return Boolean((chatView && chatView.btwIdx >= 0 && !chatView.btwEl?.hidden)
    || (chat2View && chat2View.btwIdx >= 0 && !chat2View.btwEl?.hidden));
}
function dismissOpenBtw() {
  if (chat2View && chat2View.btwIdx >= 0 && document.activeElement?.closest?.("#chat2pane")) return dismissBtw(chat2View);
  if (chatView && chatView.btwIdx >= 0) return dismissBtw(chatView);
  if (chat2View && chat2View.btwIdx >= 0) return dismissBtw(chat2View);
  return false;
}
function chatEvent(ev) {
  const v = chatView, box = v.box;
  if (ev.t === "clear") {
    box.replaceChildren(); v.failure = null; v.working = false; v.steps = []; v.stepsExpanded = false; renderLiveSteps(v); v.btws = []; v.btwIdx = -1; renderBtw(v); v.userHistory = []; v.msgs.clear(); v.tools.clear(); v.outs?.clear(); v.turn = 0; deckContextBlock(v);
    if (v.pendingStart) showOptimisticSending(v, v.pendingStart);
  }
  else if (ev.t === "btw") {
    let idx = v.btws.findIndex((x) => x.id === ev.id);
    if (idx < 0) {
      v.btws.push({ id: ev.id, q: ev.q || "", text: "", status: ev.status || "working", dismissed: false });
      idx = v.btws.length - 1;
    }
    const item = v.btws[idx];
    if (ev.q) item.q = ev.q;
    if (ev.status) item.status = ev.status;
    if (ev.text || ev.status !== "working") item.text = ev.text ?? item.text;
    if (!chatBatch) {
      item.dismissed = false;
      v.btwIdx = idx;
      renderBtw(v);
    } else if (!item.dismissed) {
      v.btwIdx = idx;
    }
  }
  else if (ev.t === "btw_delta") {
    const idx = v.btws.findIndex((x) => x.id === ev.id);
    if (idx >= 0 && ev.d) {
      v.btws[idx].text += ev.d;
      if (!chatBatch && v.btwIdx === idx) renderBtw(v);
    }
  }
  else if (ev.t === "btw_dismiss") {
    const idx = v.btws.findIndex((x) => x.id === ev.id);
    if (idx >= 0) {
      v.btws[idx].dismissed = true;
      if (v.btwIdx === idx) {
        v.btwIdx = -1;
        if (!chatBatch) renderBtw(v);
      }
    }
  }
  else if (ev.t === "steps") { v.steps = Array.isArray(ev.items) ? ev.items : []; if (!v.steps.length) v.stepsExpanded = false; renderLiveSteps(v); }
  else if (ev.t === "hidden") box.append(debugBlock(ev.why, ev.text));
  else if (ev.t === "user") {
    clearChatFailure(v);
    const flat = (s) => s.replace(/\s+/g, " ").trim(), said = flat(ev.text);
    if (v.pendingStart && said.includes(flat(v.pendingStart))) v.pendingStart = null;
    for (const q of box.querySelectorAll(".csending")) if (said.includes(flat(q.dataset.raw ?? q.firstChild.textContent))) q.remove();
    const peerFrom = AGENT_FROM.test(ev.from || "") ? ev.from : "";
    if (!peerFrom) {
      const clean = typeof cleanHistoryText === "function" ? cleanHistoryText(ev.text) : String(ev.text || "").trim();
      if (clean && v.userHistory?.[v.userHistory.length - 1] !== clean) (v.userHistory ||= []).push(clean);
    }
    box.append(userBubble(ev.text, ev.ts, peerFrom));
    if (ev.raw) box.append(debugBlock("as the agent got it", ev.raw, true));
  }
  else if (ev.t === "delta") {
    const el = chatMsg(ev.m), key = `${ev.kind}${ev.i}`;
    let blk = [...el.children].find((c) => c.dataset.k === key);
    if (!blk) {
      blk = h("div", { class: ev.kind === "text" ? "cprose live" : "cthink live", "data-k": key });
      el.append(blk);
      syncMsgClass(el);
    }
    if (ev.kind === "text") {
      blk._raw = (blk._raw || "") + ev.d;
      if (liveDirty) liveDirty.add(blk);
      else renderLiveProse(blk);
    } else {
      blk.textContent += ev.d;
    }
  } else if (ev.t === "msg") {
    const el = chatMsg(ev.m);
    if (ev.blocks) {
      const openThinks = new Set([...el.querySelectorAll("details.cthink")].map((d, i) => d.open ? i : -1).filter((i) => i >= 0));
      const openFolds = new Set([...el.querySelectorAll("details.cfold[open] > summary")].map((s) => s.textContent));
      el.replaceChildren(...mergeConsecutiveThinks(ev.blocks).map(chatBlock));
      el.querySelectorAll("details.cthink").forEach((d, i) => { if (openThinks.has(i)) d.open = true; });
      el.querySelectorAll("details.cfold").forEach((d) => { if (openFolds.has(d.querySelector("summary")?.textContent)) d.open = true; });
      syncMsgClass(el);
      el.blocks = ev.blocks;
      if (!chatBatch) foldOldSteps(box);
    }
  } else if (ev.t === "tool_end") {
    const el = v.tools.get(ev.id);
    if (el) {
      const cout = el.querySelector(".cout");
      if (cout) setToolOut(cout, ev.out || "(no output)");
      el.classList.toggle("err", !!ev.err);
    } else (v.outs ||= new Map()).set(ev.id, ev);
  } else if (ev.t === "state") {
    const wasWorking = v.working;
    v.working = ev.s === "working";
    if (v.working) clearChatFailure(v);
    else syncChatFailure(v);
    v.status.hidden = ev.s !== "working";
    if (v === chatShown()) {
      $("#say")?.classList.toggle("working", v.working);
      const sb = $("#stopbtn"); if (sb) sb.hidden = !v.working;
    }
    if (v === chat2View) syncChat2Working(v);
    renderLiveSteps(v);
    if (wasWorking && !v.working && !chatBatch) refreshGit();
    const acts = ev.s !== "working" && ev.ts && box.querySelector(`.cturnacts[data-acts="${v.turn}"]`);
    if (acts) {
      (acts.querySelector(".cts") || acts.appendChild(h("span", { class: "cts" }))).textContent = stampTime(ev.ts);
    }
  }
  else if (ev.t === "checkpoint") { if (!chatBatch) refreshGit(); }
  else if (ev.t === "menu") { fillMenu(ev); }
  else if (ev.t === "status") {
    v.lastStatus = ev;
    v.orchestrator = !!ev.orchestrator;
    const info = classifyStatus(ev, v.name);
    const shown = chatShown();
    if (v === shown) renderStatusBar(ev);
    else if (!chatBatch && info.limitsUpdated && shown?.lastStatus && lastStatusInfo?.limitKey === info.limitKey) renderStatusBar(shown.lastStatus);
    if (v === chat2View) renderChat2Status(ev);
    else if (!chatBatch && info.limitsUpdated && chat2View?.lastStatus && lastChat2StatusInfo?.limitKey === info.limitKey) renderChat2Status(chat2View.lastStatus);
  }
  else if (ev.t === "note") {
    if (ev.err) chatFailure(v, ev.text);
    else box.append(h("div", { class: "cnote" }, ev.text));
  }
  else if (ev.t === "ask") {
    const answer = (value, shown) => {
      if (v.socket?.readyState !== 1) return toast("Chat not connected yet");
      v.socket.send(JSON.stringify({ t: "answer", id: ev.id, value }));
      askDone(card, shown);
    };
    const title = h("div", { class: "cprose" });
    title.innerHTML = chatMarkdown(ev.title);
    const picked = new Set(), options = Array.isArray(ev.options) ? ev.options : [];
    const submit = ev.multi && options.length && h("button", { type: "button", class: "csubmit", disabled: true,
      onclick: () => { const pickedList = options.filter((o) => picked.has(o)); answer(pickedList, pickedList.join(", ")); } }, "Submit");
    const opts = options.map((o) => h("button", { type: "button", "aria-pressed": ev.multi ? "false" : null, onclick: (e) => {
      if (!ev.multi) return answer(o, o);
      picked.has(o) ? picked.delete(o) : picked.add(o);
      e.currentTarget.setAttribute("aria-pressed", String(picked.has(o)));
      submit.disabled = !picked.size;
    } }, o));
    const wantOwn = ev.other || !opts.length;
    const own = wantOwn && h("input", { type: "text", class: "cother", placeholder: "Type something…",
      onkeydown: (e) => { if (e.key === "Enter" && !e.isComposing && own.value.trim()) { e.preventDefault(); answer({ other: own.value.trim() }, own.value); } } });
    const sendOwn = !opts.length && own && h("button", { type: "button", class: "csubmit",
      onclick: () => { if (own.value.trim()) answer({ other: own.value.trim() }, own.value); } }, "Send");
    const skip = ev.skip && h("button", { type: "button", class: "cskip", onclick: () => answer(null, "Skipped") }, "Skip");
    const stacked = options.length > 4 || options.some((o) => String(o).length > 28); // long choices read better one per row
    const card = h("div", { class: `cask${stacked ? " stack" : ""}`, "data-id": ev.id }, title,
      h("div", {}, ...opts, ...[submit, own, sendOwn, skip].filter(Boolean)));
    box.append(card);
  } else if (ev.t === "answered") {
    for (const c of box.querySelectorAll(`.cask[data-id="${CSS.escape(ev.id)}"]`)) askDone(c, ev.choice || "", ev.how);
  } else if (ev.t === "queued") {
    const waiting = () => [...box.querySelectorAll(".csending")];
    const act = (label, then) => h("button", { type: "button", ...label === "Send now" ? { class: "qnow", title: "Ctrl+Enter" } : {}, onclick: () => {
      if (v.socket?.readyState !== 1) return toast("Chat not connected yet");
      waiting().forEach((q) => q.querySelectorAll(".qacts button").forEach((b) => { b.disabled = true; }));
      then();
    } }, label);
    const keys = ev.keys === true ? ["sendnow", "edit"] : Array.isArray(ev.keys) ? ev.keys : [];
    const acts = [...keys.includes("sendnow") ? [act("Send now", () => v.socket.send(JSON.stringify({ t: "sendnow" })))] : [],
      ...ev.from || !keys.includes("edit") ? [] : [act("Edit", () => {
        const texts = waiting().map((q) => (q.dataset.from ? `[from ${q.dataset.from}] ` : "") + stripMentionNote(q.dataset.raw ?? q.firstChild.textContent));
        v.socket.send(JSON.stringify({ t: "unhold" }));
        if (v === chat2View && $("#chat2msg")) {
          resetHistoryNav("chat2");
          const inp = $("#chat2msg");
          inp.value = [...texts, inp.value].filter(Boolean).join("\n");
          fitMsg(inp); syncChat2HasText(); inp.focus();
        } else {
          editInBox([...texts, $("#msg").value].filter(Boolean).join("\n"));
        }
      })]];
    if (!acts.length) { acts.push(h("span", { class: "qnote" }, "Sending…")); if (!ev.from && sendNowNext?.name === v.name) sendNowNext = null; }
    const [qSaid, qRest] = splitAttached(stripMentionNote(ev.text));
    const flatQ = (s) => String(s || "").replace(/\s+/g, " ").trim(), qtxt = flatQ(stripMentionNote(ev.text));
    for (const q of box.querySelectorAll('.csending[data-local="1"]')) if (flatQ(stripMentionNote(q.dataset.raw)) === qtxt) q.remove();
    box.append(h("div", { class: `cmsg user cqueued csending${ev.from ? " cpeer" : ""}`, "data-id": ev.id,
      "data-raw": ev.text, ...(ev.from ? { "data-from": ev.from } : {}) },
      h("span", {}, qSaid), attachedFold(qRest), ev.from ? peerLine("From", ev.from) : "",
      h("div", { class: "qacts" }, ...acts)));
    if (!ev.from && keys.includes("sendnow") && sendNowNext?.name === v.name && Date.now() - sendNowNext.at < 10e3 && !chatBatch) { // after Ctrl+Enter
      sendNowNext = null;
      sendWaitingNow(v);
    }
  } else if (ev.t === "unqueued") box.querySelector(`.cqueued[data-id="${CSS.escape(ev.id)}"]`)?.remove();
  if (ev.t === "user") {
    const n = v.turn = (v.turn || 0) + 1;
    box.append(h("button", { type: "button", class: "cturn", "data-for": n, onclick: () => foldTurn(n, v) }));
    const save = (kind, label) => h("button", { type: "button", onclick: (e) => saveTurn(n, kind, e.target, v) }, label);
    box.append(h("div", { class: "cturnacts", "data-acts": n, hidden: "" },
      h("button", { type: "button", class: "cturnhide", onclick: () => foldTurn(n, v) }, "Hide reply"),
      save("turn", "Save turn"), save("nl", "Save messages")));
    if (!chatBatch) turnBar(n, v);
  }
  if (v.turn && /^(delta|msg|note|ask)$/.test(ev.t)) {
    const fresh = [];
    for (let el = box.lastElementChild; el && !el.dataset.turn && !el.matches(".cturn, .cmsg.user:not(.cqueued)"); el = el.previousElementSibling) {
      if (!el.matches(".cturnacts, .cqueued")) fresh.push(el);
    }
    for (const el of fresh) {
      el.dataset.turn = v.turn;
      el.classList.toggle("folded", box.querySelector(`.cturn[data-for="${v.turn}"]`)?.classList.contains("shut"));
    }
    const acts = box.querySelector(`.cturnacts[data-acts="${v.turn}"]`);
    if (acts) {
      if (acts.hidden) acts.hidden = ![...box.querySelectorAll(`:scope > [data-turn="${v.turn}"]`)]
        .some((el) => el.textContent.trim() || el.querySelector(".ctool") || [...el.querySelectorAll(".cprose.live")].some((b) => b._raw?.trim()));
      box.append(acts);
    }
    if (!chatBatch) turnBar(v.turn, v);
  }
  for (const q of box.querySelectorAll(".cqueued")) if (q !== box.lastElementChild) box.append(q);
}
function stampTime(ts) {
  const d = new Date(ts * 1000), t = d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  return d.toDateString() === new Date().toDateString() ? t : `${d.toLocaleDateString([], { month: "short", day: "numeric" })}, ${t}`;
}
function debugBlock(why, text, open = false) {
  return h("details", { class: "cdebug", ...(open ? { open: "" } : {}) }, h("summary", {}, `Deck debug · ${why}`), h("pre", {}, text));
}
function deckContextBlock(v) {
  const block = debugBlock("Deck's instructions to the agent", "…");
  v.box.prepend(block);
  api("GET", `${hostBase(hostOf(v.name))}/api/deck-context`).then(({ text }) => { block.querySelector("pre").textContent = text; })
    .catch(() => { block.querySelector("pre").textContent = "(couldn't load them from this chat's host)"; });
}
const AGENT_FROM = /^(agent in .+|another agent)$/;
function peerLine(dir, who) {
  const full = who.replace(/^agent in /, ""), s = full.includes("/") && sessions.find((x) => x.name === full);
  const name = s ? `${s.title || s.label}${hostOf(full) !== HOME_HOST ? ` · ${hostLabel(hostOf(full))}` : ""}` : full;
  return h("div", { class: "cfrom" }, `${dir} `, s ? h("button", { type: "button", class: "csess", title: full,
    onclick: (e) => { e.stopPropagation(); openSession(full); } }, name) : h("span", {}, name));
}
const SEND_RE = /(?:\/peer\/([^/\s'"]+))?\/api\/agent\/sessions\/([^/\s'"?]+)\/send/;
const safeDecode = (s) => { try { return decodeURIComponent(s); } catch { return s; } };
function sentTo(args, host) {
  const cmd = typeof args.command === "string" ? args.command : typeof args.CommandLine === "string" ? args.CommandLine : "";
  const m = cmd && cmd.match(SEND_RE);
  if (!m) return null;
  const c = cmd.replace(/'\\''/g, "'").replace(/'"(\$\{?\w+\}?)"'/g, "$1");
  let text = "", t = c.match(/"text"\s*:\s*"((?:[^"\\]|\\.)*)"/);
  try { text = t ? JSON.parse(`"${t[1]}"`) : ""; } catch { text = t[1]; }
  if (!t && (t = c.match(/\btext\s*=\s*(?:'((?:[^']|'')*)'|"([^"]*)")/))) text = t[1] !== undefined ? t[1].replace(/''/g, "'") : t[2];
  return { to: `${m[1] ? safeDecode(m[1]) : host}/${safeDecode(m[2])}`, text };
}
function userBubble(text, ts, from = "") {
  const t = text.trim(), [said, rest] = splitAttached(stripMentionNote(text));
  if (/^\/[a-z][\w:-]*(\s[^\n]*)?$/i.test(t) || /^\[Request interrupted by user/.test(t)) {
    return h("div", { class: "cmsg user cslash" }, h("span", {}, t.startsWith("[") ? "Interrupted" : t),
      ts ? h("span", { class: "cts" }, `· ${stampTime(ts)}`) : "");
  }
  const back = h("button", { type: "button", onclick: (e) => {
    e.stopPropagation();
    const quote = `Let's go back to this:\n"${said}"\n`;
    if (chat2View && chat2View.box.contains(el) && $("#chat2msg")) {
      resetHistoryNav("chat2");
      const inp = $("#chat2msg");
      inp.value = quote;
      fitMsg(inp); syncChat2HasText(); inp.focus();
    } else {
      editInBox(quote);
    }
    el.classList.remove("open");
  } }, "↩ Back to this");
  const fold = h("button", { type: "button", onclick: (e) => {
    e.stopPropagation();
    el.classList.remove("open");
    el.classList.add("shut");
    el.title = "Collapsed: tap to show it all";
  } }, "Collapse");
  const body = h("span", {}, said);
  const el = h("div", { class: `cmsg user${from ? " cpeer" : ""}`, onclick: () => {
    if (!getSelection().isCollapsed) return;
    if (el.classList.contains("shut")) { el.classList.remove("shut"); el.removeAttribute("title"); return; }
    if (!el.classList.contains("open")) fold.hidden = !foldable(body);
    el.classList.toggle("open");
  } }, body, attachedFold(rest), from ? peerLine("From", from) : "", ts ? h("div", { class: "cts" }, stampTime(ts)) : "",
  h("div", { class: "uacts" }, fold, back));
  return el;
}
function foldable(body) {
  const s = getComputedStyle(body), line = parseFloat(s.lineHeight) || parseFloat(s.fontSize) * 1.5;
  return body.getBoundingClientRect().height / uiZoom() > 2.5 * line || !!body.parentElement.querySelector(".cattached");
}
const DECK_MENTION_NOTE = /\n\n\[Deck: mentioned sessions: [^\n]+\]$/;
const stripMentionNote = (s) => s.replace(DECK_MENTION_NOTE, "");
const ATTACHED = "\n\n---\nAttached:\n\n", ATTACHED_HEAD = "---\nAttached:\n\n";
function splitAttached(text) {
  if (text.startsWith(ATTACHED_HEAD)) return ["", text.slice(ATTACHED_HEAD.length).trim()];
  const cut = text.indexOf(ATTACHED);
  return cut < 0 ? [text, ""] : [text.slice(0, cut), text.slice(cut + ATTACHED.length).trim()];
}
function attachedFold(rest) {
  if (!rest) return "";
  const titles = [...rest.matchAll(/^## \d+\. (.+)$/gm)].map((m) => m[1]);
  const body = h("div", { class: "cprose" });
  body.innerHTML = chatMarkdown(rest);
  return h("details", { class: "cattached", onclick: (e) => e.stopPropagation() },
    h("summary", {}, `Attached (${titles.length || 1}): ${titles.join(", ") || "shelf items"}`), body);
}
function foldTurn(n, v = chatView) {
  const box = v.box, bar = box.querySelector(`.cturn[data-for="${n}"]`), shut = !bar.classList.contains("shut");
  bar.classList.toggle("shut", shut);
  for (const el of box.querySelectorAll(`:scope > [data-turn="${n}"], .cturnacts[data-acts="${n}"]`)) el.classList.toggle("folded", shut);
  turnBar(n, v);
  if (shut && bar.getBoundingClientRect().top < box.getBoundingClientRect().top) bar.scrollIntoView({ block: "start" });
}
let sendNowNext = null;
function sendWaitingNow(v = chatView) {
  if (!v || v.socket?.readyState !== 1) return false;
  const waiting = [...v.box.querySelectorAll(".csending")];
  if (!waiting.some((q) => q.querySelector(".qnow:not([disabled])"))) return false;
  waiting.forEach((q) => q.querySelectorAll(".qacts button").forEach((b) => { b.disabled = true; }));
  v.socket.send(JSON.stringify({ t: "sendnow" }));
  return true;
}
let chatBatch = false, liveDirty = null;
function turnBar(n, v = chatView) {
  const bar = v.box.querySelector(`.cturn[data-for="${n}"]`);
  if (bar) setBars([measureBar(bar, undefined, undefined, v)]);
}
function refreshBars(force = true, target = null) {
  const list = target ? [target] : [chatView, chat2View].filter(Boolean);
  for (const v of list) {
    const box = v.box;
    if (!box?.isConnected || box.classList.contains("parked")) continue;
    const font = parseFloat(getComputedStyle(box).fontSize), key = `${box.clientWidth}/${font}`;
    if (!force && v.barsKey === key) continue;
    v.barsKey = key;
    const parts = new Map();
    for (const el of box.children) if (el.dataset.turn) (parts.get(el.dataset.turn) || parts.set(el.dataset.turn, []).get(el.dataset.turn)).push(el);
    setBars([...box.querySelectorAll(":scope > .cturn")].map((bar) => measureBar(bar, parts.get(bar.dataset.for) || [], font, v)));
  }
}
function measureBar(bar, els, font, v = chatView) {
  const box = v.box;
  els = els ?? box.querySelectorAll(`:scope > [data-turn="${bar.dataset.for}"]`);
  font = font ?? parseFloat(getComputedStyle(box).fontSize);
  const parts = els.length;
  let long = true;
  if (parts && !bar.classList.contains("shut")) {
    const drawn = [...els].map((el) => el.getBoundingClientRect()).filter((r) => r.height);
    const height = drawn.length ? (Math.max(...drawn.map((r) => r.bottom)) - Math.min(...drawn.map((r) => r.top))) / uiZoom() : 0;
    long = height >= 12 * 1.45 * font;
  }
  return { bar, parts, long };
}
function setBars(list) {
  for (const { bar, parts, long } of list) {
    bar.hidden = !parts || !long;
    bar.textContent = bar.classList.contains("shut") ? `Reply hidden · ${parts} part${parts === 1 ? "" : "s"}` : "Hide reply";
  }
}

// ---- Two-chat view (PC): second live chat pane expanded from the right-edge thin column (#chat2rail) ----
let chat2Wanted = false;
try { chat2Wanted = localStorage.getItem(CHAT2_OPEN_KEY) === "1"; } catch { /* fine */ }
function saveChat2State() {
  try {
    localStorage.setItem(CHAT2_OPEN_KEY, chat2Wanted ? "1" : "");
    if (chat2Name && !isDraft(chat2Name)) localStorage.setItem(CHAT2_SESS_KEY, chat2Name);
  } catch { /* fine */ }
}
function chat2Candidates() {
  return sessions.filter((s) => s.chat && !s.offline && (s.running || s.draft || s.name === attached || s.name === chat2Name))
    .sort((a, b) => (a.host === HOME_HOST ? 0 : 1) - (b.host === HOME_HOST ? 0 : 1) || (b.created || 0) - (a.created || 0));
}
function syncChat2HasText() {
  $("#chat2say")?.classList.toggle("has-text", Boolean($("#chat2msg")?.value.trim() || (chat2Name && sessionAttaches.get(chat2Name)?.length)));
}
function syncChat2Working(v) {
  const working = Boolean(v?.working);
  const w = $("#chat2working"), stop = $("#chat2stop"), say = $("#chat2say");
  if (w) w.hidden = !working;
  if (stop) stop.hidden = !working;
  say?.classList.toggle("working", working);
}
function syncChat2Toolbar() {
  const msgbar = $("#chat2say .msgbar");
  if (!msgbar) return;
  const curType = sessions.find((x) => x.name === chat2Name)?.type || "";
  const isAgy = curType === "agy";
  const hasMode = Boolean(curType && curType !== "pi");
  const isOrch = isAgy && !!chat2View?.orchestrator;
  for (const b of msgbar.querySelectorAll(".chatonly:not(.statusring)")) {
    b.hidden = !chat2View
      || (b.classList.contains("agyonly") && !isAgy)
      || (b.classList.contains("modeonly") && !hasMode)
      || (b.classList.contains("orchonly") && !isOrch)
      || (b.classList.contains("noorch") && isOrch);
  }
}
function renderChat2Status(ev) {
  const bar = $("#chat2bar");
  const info = ev && chat2View ? classifyStatus(ev, chat2View.name) : null;
  lastChat2StatusInfo = info;
  if (bar) bar.dataset.model = info?.model || "";
  applyStatusButtons(info, { msgbar: $("#chat2say .msgbar"), ring: $("#chat2statusring"), target: chat2Name });
  syncChat2Toolbar();
  if (!bar) return;
  if (!info || prefs.statusbar === false) {
    bar.hidden = true;
    return;
  }
  const items = buildStatusItems(info);
  bar.hidden = !items.length;
  bar.replaceChildren(...items.map((x) => h("span", { class: `fpart${x.cls ? ` ${x.cls}` : ""}` }, x.text)));
}
function detachChat2() {
  if (!chat2View) return;
  closeChat2Palette();
  stopChat2Dictation();
  useChat2Draft(null);
  if (menuReq && menuReq.pop === $("#chat2msgmenu")) closeMenu();
  const v = chat2View;
  v.atEnd = v.box.scrollHeight - v.box.scrollTop - v.box.clientHeight < 60;
  v.scroll = v.box.scrollTop;
  v.box._atEnd = v.atEnd;
  v.box.classList.add("parked");
  v.stepsEl.remove();
  v.btwEl.remove();
  if (v !== chatView) chatStack().append(v.box);
  chat2View = null;
  lastChat2StatusInfo = null;
  syncToLatest2();
  syncChat2Working(null);
  renderChat2Status(null);
  renderChat2Attached();
}
function attachChat2(name) {
  const pane = $("#chat2pane"), stack = $("#chat2stack"), body = $("#chat2body"), empty = $("#chat2empty"), say = $("#chat2say");
  if (!pane || !stack) return;
  if (!name || !sessions.some((s) => s.name === name && s.chat)) {
    detachChat2();
    chat2Name = "";
    if (empty) empty.hidden = false;
    if (say) say.hidden = true;
    syncChat2Picker();
    saveChat2State();
    return;
  }
  if (name === attached) {
    swapChats();
    return;
  }
  if (chat2View?.name !== name) {
    detachChat2();
    const v = chatViewFor(name);
    chat2View = v;
    chat2Name = name;
    v.box.classList.remove("parked");
    stack.replaceChildren(v.box, toLatest2());
    if (v.stepsEl.parentNode !== body) body.append(v.stepsEl);
    if (v.btwEl.parentNode !== body) body.append(v.btwEl);
    renderLiveSteps(v);
    renderBtw(v);
    syncChat2Working(v);
    renderChat2Attached();
    useChat2Draft(name);
    syncChat2HasText();
    renderChat2Status(v.lastStatus || null);
    if (empty) empty.hidden = true;
    if (say) say.hidden = false;
    if ($("#chat2msg")) fitMsg($("#chat2msg"));
    refreshBars(true, v);
    const restore = () => { if (v.atEnd && prefs.chatjump !== false) chatToEnd(v.box); else v.box.scrollTop = v.scroll; };
    restore();
    syncToLatest2();
    requestAnimationFrame(() => { if (chat2View === v) { restore(); syncToLatest2(); } });
  }
  connectChat(name);
  syncChat2Picker();
  saveChat2State();
}
function syncChat2Chips() {
  for (const el of document.querySelectorAll("#chips .chip[data-name]")) {
    const n = el.dataset.name;
    const isRight = chat2On && Boolean(chat2Name) && n === chat2Name;
    const isLeft = chat2On && Boolean(attached) && n === attached;
    el.classList.toggle("on2", isRight);
    if (isLeft) el.dataset.pane = "L";
    else if (isRight) el.dataset.pane = "R";
    else delete el.dataset.pane;
  }
}
function syncChat2Picker() {
  const titleEl = $("#chat2title"), iconEl = $("#chat2icon"), swapBtn = $("#chat2swap");
  const list = chat2Candidates();
  if (chat2On && (!chat2Name || !list.some((s) => s.name === chat2Name))) {
    const next = list.find((s) => s.name !== attached);
    if (next) return attachChat2(next.name);
    detachChat2();
    chat2Name = "";
    if ($("#chat2empty")) $("#chat2empty").hidden = false;
    if ($("#chat2say")) $("#chat2say").hidden = true;
  }
  const cur = chat2Name ? list.find((s) => s.name === chat2Name) : null;
  const multiHost = new Set(list.map((s) => s.host)).size > 1;
  if (titleEl) {
    titleEl.textContent = cur
      ? `${cur.title || cur.label}${multiHost ? ` · ${hostLabel(cur.host)}` : ""}`
      : (list.length ? "Pick a chat" : "No other chats");
  }
  if (iconEl) {
    if (cur) {
      iconEl.style.setProperty("--tint", tint(cur.name));
      iconEl.replaceChildren(cur.type === "terminal" ? "$" : cur.computer ? ICON.computer : icon(cur.type));
    } else {
      iconEl.replaceChildren();
    }
  }
  if (swapBtn) swapBtn.disabled = !chat2Name || !attached || chat2Name === attached;
  syncChat2Chips();
}
function setChat2(on, pickName = "", { suspend = false } = {}) {
  if (on && !wide.matches) return;
  if (on) chat2Wanted = true;
  else if (!suspend) chat2Wanted = false;
  setChat2On(Boolean(on));
  if (on) closeAuxPanes();
  const pane = $("#chat2pane");
  if (pane) pane.hidden = !chat2On;
  if (chat2On) {
    let saved = "";
    try { saved = localStorage.getItem(CHAT2_SESS_KEY) || ""; } catch { /* fine */ }
    const cands = chat2Candidates();
    const target = [pickName, chat2Name, saved].find((n) => n && n !== attached && cands.some((s) => s.name === n))
      || cands.find((s) => s.name !== attached)?.name || "";
    attachChat2(target);
  } else {
    detachChat2();
    syncChat2Picker();
    saveChat2State();
  }
  syncSplit();
  fit?.fit();
  refreshBars(false);
}
function restoreChat2() {
  if (chat2Wanted && wide.matches && !chat2On && !$("#app")?.classList.contains("review")) setChat2(true);
}
function openChat2(name) {
  if (!wide.matches) return openSession(name);
  if (name === attached) {
    if (chat2On && chat2Name) swapChats();
    else setChat2(true);
    return;
  }
  setChat2(true, name);
}
function swapChats() {
  if (!chat2On || !chat2Name || !attached || chat2Name === attached) return;
  const left = attached, right = chat2Name;
  swappingChats = true;
  try {
    detachChat2();
    chat2Name = "";
    openSession(right);
  } finally {
    swappingChats = false;
  }
  if (sessions.some((s) => s.name === left && s.chat)) attachChat2(left);
}

$("#chat2head")?.addEventListener("click", () => setChat2(true));
$("#chat2close")?.addEventListener("click", () => setChat2(false));
$("#chat2swap")?.addEventListener("click", () => swapChats());
$("#chat2new")?.addEventListener("click", () => openNew("", false, { pane: "chat2" }));
$("#chat2new")?.addEventListener("contextmenu", (e) => { e.preventDefault(); openNew("", true, { pane: "chat2" }); });
$("#chat2titlebtn")?.addEventListener("click", (e) => {
  const list = chat2Candidates();
  const r = e.currentTarget.getBoundingClientRect();
  const multiHost = new Set(list.map((s) => s.host)).size > 1;
  popMenu(r.left, r.bottom + 4, (item) => [
    ...list.map((s) => {
      const tag = s.name === chat2Name ? " ✓" : s.name === attached ? " (left)" : "";
      const label = `${s.title || s.label}${multiHost ? ` · ${hostLabel(s.host)}` : ""}${tag}`;
      return item(label, () => {
        if (s.name === attached) swapChats();
        else attachChat2(s.name);
      });
    }),
    item("+ New chat", () => openNew("", false, { pane: "chat2" })),
  ], e.currentTarget);
});
$("#chat2stop")?.addEventListener("click", () => {
  if (chat2View?.socket?.readyState !== 1) return toast("Chat not connected yet");
  chat2View.socket.send(JSON.stringify({ t: "abort" }));
});
$("#chat2msg")?.addEventListener("input", (e) => { fitMsg(e.target); syncChat2HasText(); updateChat2Palette(); });
$("#chat2msg")?.addEventListener("keydown", (e) => {
  if (handleChat2PaletteKey(e)) return;
  if (handleChat2HistoryKey(e)) return;
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    const sendNow = e.ctrlKey || e.metaKey;
    if (sendNow && !e.target.value.trim() && chat2View && sendWaitingNow(chat2View)) return;
    const form = $("#chat2say");
    if (form) { form._sendNow = sendNow; form.requestSubmit(); }
  }
});
$("#chat2say")?.addEventListener("submit", (e) => {
  e.preventDefault();
  closeChat2Palette();
  stopChat2Dictation(true);
  if (menuReq && menuReq.pop === $("#chat2msgmenu")) closeMenu();
  const form = e.currentTarget, inp = $("#chat2msg"), v = chat2View;
  const forceNow = !!form._sendNow;
  form._sendNow = false;
  if (!v) return;
  if ((sessionAttaches.get(v.name) || []).some((a) => a.fixed)) return toast("Wait for files to finish uploading");
  const rawVal = inp?.value || "";
  const typed = withAttachedFor(v.name, rawVal).trim();
  if (!typed) return;
  const btwMatch = /^\/btw(?:\s+([\s\S]*))?$/i.exec(typed);
  if (btwMatch) {
    const q = (btwMatch[1] || "").trim();
    if (!q) {
      inp.value = "";
      resetHistoryNav("chat2");
      keepChat2Draft();
      sessionAttaches.delete(v.name);
      renderChat2Attached();
      fitMsg(inp);
      syncChat2HasText();
      if (!reopenBtw(v)) toast("Usage: /btw <question>");
      inp.focus();
      return;
    }
    const s = sessions.find((x) => x.name === v.name);
    if (s?.offline) return toast("That host is offline");
    if (isDraft(v.name)) return toast("Send a first message before using /btw");
    const payload = { t: "say", d: typed, via: VIA };
    if (v.socket?.readyState === 1) v.socket.send(JSON.stringify(payload));
    else if (!queueChatPayload(v, payload)) return toast("Chat not connected yet");
    recordSentMessage(v.name, rawVal);
    resetHistoryNav("chat2");
    inp.value = "";
    keepChat2Draft();
    sessionAttaches.delete(v.name);
    renderChat2Attached();
    fitMsg(inp);
    syncChat2HasText();
    inp.focus();
    return;
  }
  const s = sessions.find((x) => x.name === v.name);
  if (s?.offline) return toast("That host is offline");
  const text = withMentions(typed, v.name);
  const modeNow = prefs.sendmode === "now";
  const now = forceNow ? !modeNow : modeNow;
  if (isDraft(v.name)) {
    const d = getDraft(v.name);
    const restore = () => {
      if (chat2View === v && !inp.value) {
        inp.value = rawVal;
        fitMsg(inp);
        syncChat2HasText();
      }
    };
    recordSentMessage(v.name, rawVal);
    resetHistoryNav("chat2");
    inp.value = "";
    keepChat2Draft();
    sessionAttaches.delete(v.name);
    renderChat2Attached();
    fitMsg(inp);
    syncChat2HasText();
    if (d?.committing || typed.startsWith("/")) {
      const payload = { t: "say", d: text, via: VIA, ...(now ? { now: true } : {}) };
      if (!queueChatPayload(v, payload)) return toast("Chat not connected yet");
      setOptimisticWorking(v, true);
      if (!d?.committing) {
        materializeDraft(v.name, { text: "" }).then((real) => {
          if (!real) {
            const i = v.outbox?.indexOf(payload) ?? -1;
            if (i >= 0) v.outbox.splice(i, 1);
            setOptimisticWorking(v, false);
            restore();
          }
        });
      }
    } else {
      materializeDraft(v.name, { text }).then((real) => { if (!real) restore(); });
    }
    inp.focus();
    return;
  }
  if (now && v.working) sendNowNext = { name: v.name, at: Date.now() };
  const payload = { t: "say", d: text, via: VIA, ...(now ? { now: true } : {}) };
  if (v.socket?.readyState === 1) {
    v.socket.send(JSON.stringify(payload));
    showOptimisticSending(v, text);
  } else if (!queueChatPayload(v, payload)) {
    return toast("Chat not connected yet");
  }
  recordSentMessage(v.name, rawVal);
  resetHistoryNav("chat2");
  if (!typed.startsWith("/")) setOptimisticWorking(v, true);
  inp.value = "";
  keepChat2Draft();
  sessionAttaches.delete(v.name);
  renderChat2Attached();
  fitMsg(inp);
  syncChat2HasText();
  inp.focus();
});

registerCoreHooks({ setChat2, syncChat2Picker });
registerCoreHooks({ restoreChat2 });

const setChatShell = (v) => { chatShell = v; };
const setSendNowNext = (v) => { sendNowNext = v; };

export {
  attachChat, chat2Name, chat2View, chatCache, chatShell, chatShown, connectChat, dismissBtw, dismissOpenBtw, evictChat,
  flushChatOutbox, hasOpenBtw, migrateDraftChat, noteChats, openChat2, parkChat, parseContextPct, pruneChatCopies,
  queueChatPayload, refreshBars, refreshStatusBar, renderChat2Status, renderDraftStatus, renderStatusBar, reopenBtw,
  sendNowNext, sendWaitingNow, setChat2, setChatShell, setOptimisticWorking, setSendNowNext, showOptimisticSending,
  statusInfo, swapChats, syncChat2HasText, syncChat2Picker, syncChat2Toolbar, thinkBlock, toolArg,
};
