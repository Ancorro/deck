// @ts-check
import {
  $, AGENT_NAME, api, closeSocket, copyText, dropDraft, fmtSize, getDraft, h, HOME_HOST, hostBase, hostOf, ICON,
  icon, isDraft, modelTitle, popMenu, readKey, route, S, toast, uiZoom, upsertSession, wide, writeKey, wsPath,
} from "./01-core.js";
import { loadPrefs, placeHarness, saveState, sessionKey, setPane, syncToolbarVisibility } from "./02-prefs.js";
import { hostHasBrain, materializeDraft, openNew } from "./05-tabs.js";
import { VIA, detach, openSession, restoreTerminal } from "./06-terminal.js";
import { chatMarkdown } from "./08-markdown.js";
import {
  agentEfforts, attachItemsOf, cleanHistoryText, closeChat2Palette, closeMenu, editInBox, fillMenu, fitMsg, handleHistoryKey,
  handlePaletteKey, keepChat2Draft, migrateComposerKey, modelEfforts, modelLabel, recordSentMessage, renderAttached, renderChat2Attached,
  resetHistoryNav, sessionAttaches, stopChat2Dictation, updatePalette, useChat2Draft, withAttachedFor,
  withMentions,
} from "./09-composer.js";
import { copyTurn, loadShelf, projBar, renderProjBar, saveTurn } from "./10-shelf.js";
import { refreshGit } from "./12-code.js";
import { hostLabel } from "./13-settings.js";
import { runCustomCommand } from "./16-custom.js";

/** @typedef {{ model: string; context: string[]; limits: string[]; cost: string[]; other: string[]; mode: string; folder: string; host: string; limitKey: string; limitsUpdated: boolean }} StatusInfo */
/** @typedef {HTMLElement & { _atEnd?: boolean; _w?: number; _h?: number; _hot?: string; _scrollRaf?: number; _scrollTarget?: number | null; _raw?: string; _user?: boolean; blocks?: Block[]; _lazyArgs?: Record<string, unknown>; _lazyOut?: string }} ChatEl */

/** @param {Session[]} list */
function noteChats(list) { S.chatNames = new Set(list.filter((s) => s.chat).map((s) => s.name)); }

const STATUS_DEFAULTS = ["model", "context", "limits", "cost", "mode", "other"];
/** @type {Record<string, string>} */
const MODE_LABELS = {
  bypassPermissions: "Bypass permissions", bypass: "Bypass permissions", "danger-full-access": "Skip permissions",
  "agent-full-access": "Skip permissions", agent: "Auto review",
  yolo: "Skip permissions", acceptEdits: "Accept edits", "accept-edits": "Accept edits", edits: "Accept edits",
  auto: "Auto", ask: "Ask", manual: "Ask", "on-request": "Ask", untrusted: "Ask all",
  "workspace-write": "Workspace write", "read-only": "Read-only", dontAsk: "Don't ask", build: "Build", plan: "Plan", default: "Ask",
};
/** @type {Record<string, string>} */
const EFFORT_LABELS = {
  off: "Off", minimal: "Minimal", low: "Low", medium: "Medium", high: "High",
  xhigh: "Extra high", max: "Max", ultra: "Ultra", persistent: "Persistent",
};
const EFFORT_RE = /^(?:off|minimal|low|medium|high|xhigh|max|ultra|persistent)$/i;
const MODEL_EFFORT_SUFFIX_RE = /^(?:(.+?)-(off|minimal|low|medium|high|xhigh|max|ultra|persistent)|(.+?)\s+\((off|minimal|low|medium|high|xhigh|max|ultra|persistent)\))$/i;

/** @param {string} iso */
function resetText(iso) {
  const at = new Date(iso), now = new Date();
  if (Number.isNaN(at.getTime())) return "";
  const time = at.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  const day = at.toDateString() === now.toDateString() ? "" : `${at.toLocaleDateString([], { weekday: "short" })} `;
  return `, ${at < now ? "reset" : "resets"} ${day}${time}`;
}

/** A role nobody picked runs at High, or at its model's highest effort when it has no High (agy's own rule; it reports no effort for these).
 * @param {string} val */
function presetEffort(val) {
  const name = / \(Default\)$/.test(val) ? val.replace(/ \(Default\)$/, "") : "";
  if (!name) return val;
  const has = agentEfforts("agy", name);
  const effort = !has.length || has.includes("high") ? "high" : has[has.length - 1];
  return `${name} (${EFFORT_LABELS[effort] || effort}, default)`;
}

/** @param {string} p @returns {string} */
function fullStatusPart(p) {
  const s = String(p || "").trim();
  if (!s) return "";
  const timed = /^(.*), resets (\S+Z)$/.exec(s);
  if (timed) return fullStatusPart(timed[1]) + resetText(timed[2]);
  const withUsed = (/** @type {string} */ tail) => (/^\s*\d+%$/.test(tail) ? `${tail} used` : tail);
  /** @type {[RegExp, (m: RegExpMatchArray) => string][]} */
  const rules = [
    [/^ctx\b(.*)$/i, (m) => `Context${m[1]}`],
    [/^(\S+\s+)?5h\b(.*)$/i, (m) => `${m[1] || ""}5-hour${withUsed(m[2])}`],
    [/^(\S+\s+)?(?:wk|7d)\b(.*)$/i, (m) => `${m[1] || ""}Weekly${withUsed(m[2])}`],
    [/^(\S+\s+)?(\d+)([dh])\b(.*)$/i, (m) => `${m[1] || ""}${m[2]}-${m[3].toLowerCase() === "d" ? "day" : "hour"}${withUsed(m[4])}`],
    [/^(plan|exec):\s*(.+)$/i, (m) => `${m[1].toLowerCase() === "plan" ? "Planner" : "Executor"}: ${presetEffort(m[2])}`],
  ];
  for (const [re, fn] of rules) { const m = s.match(re); if (m) return fn(m); }
  return /^med$/i.test(s) ? "Medium" : s;
}

/** @type {Map<string, { ts: number; limits: string[] }>} */
const latestAgentLimits = new Map();

/** @param {string | null} sessName @param {string} model @param {string[]} limits */
function limitBucketKey(sessName, model, limits) {
  const kind = (sessName && S.sessions.find((x) => x.name === sessName)?.type) || "";
  if (kind === "claude" || kind === "codex") return kind;
  if (kind !== "agy" || limits.some((x) => /^(?:gemini|claude|gpt)\s/i.test(x))) return "";
  const m = model.toLowerCase();
  if (/\b(?:claude|opus|sonnet|haiku|gpt)\b/.test(m)) return "agy:3p";
  return /\b(?:gemini|orchestrator|neon|carbon|hydrogen|argon)\b/.test(m) ? "agy:gemini" : "";
}

/** @param {EventOf<"status">} ev @param {string | null} sessName @param {string} model @param {string[]} limits */
function syncLatestLimits(ev, sessName, model, limits) {
  const key = limitBucketKey(sessName, model, limits);
  if (!key) return { limits, updated: false, key: "" };
  const ts = Number(ev.ts) || 0;
  const prev = latestAgentLimits.get(key);
  if (limits.length) {
    if (!prev || ts >= prev.ts) {
      const updated = !prev || ts > prev.ts || prev.limits.join("|") !== limits.join("|");
      latestAgentLimits.set(key, { ts, limits: [...limits] });
      return { limits, updated, key };
    }
    return { limits: [...prev.limits], updated: false, key };
  }
  return prev && prev.ts >= ts ? { limits: [...prev.limits], updated: false, key } : { limits, updated: false, key };
}

/** @param {string} p */
function statusBucket(p) {
  if (/^(?:ctx|context)\b/i.test(p)) return "context";
  if (/^(?:\S+\s+)?(?:5h|5-hour|wk|7d|\d+-?(?:day|hour)|week|weekly|hour|limit)\b/i.test(p)) return "limits";
  if (/^\$\d/.test(p)) return "cost";
  return "other";
}

/** @param {string | null} sessName */
function sessionLocation(sessName) {
  const s = sessName ? S.sessions.find((x) => x.name === sessName) : null;
  if (!s) return { host: "", folder: "" };
  const p = s.folder || s.cwd || s.project || "";
  return { host: s.host ? String(hostLabel(s.host)) : "", folder: p ? p.replace(/[\\/]+$/, "").split(/[\\/]/).pop() || "" : "" };
}

/** @param {EventOf<"status">} ev @param {string | null} [sessName] @returns {StatusInfo} */
function classifyStatus(ev, sessName = S.attached) {
  const parts = (ev.parts || []).map((p, i) => (i === 0 ? String(p || "") : fullStatusPart(p)));
  const mode = (ev.mode && MODE_LABELS[ev.mode]) ?? (ev.mode || "");
  const loc = sessionLocation(sessName);
  /** @type {StatusInfo} */
  const out = { model: parts[0] || "", context: [], limits: [], cost: [], other: [], mode, ...loc, limitKey: "", limitsUpdated: false };
  for (const p of parts.slice(1)) if (p) out[statusBucket(p)].push(p);
  const synced = syncLatestLimits(ev, sessName, out.model, out.limits);
  return Object.assign(out, { limits: synced.limits, limitKey: synced.key, limitsUpdated: synced.updated });
}

/** @param {string[] | undefined} list */
function parseContextPct(list) {
  for (const p of list || []) {
    let m;
    if ((m = p.match(/(?:ctx|context)\D*(\d+)%\s*left/i))) return Math.max(0, Math.min(100, 100 - +m[1]));
    if ((m = p.match(/(?:ctx|context)\D*(\d+)%/i))) return Math.max(0, Math.min(100, +m[1]));
  }
  return null;
}

/** @param {StatusInfo} info @param {string} fmt */
function formatCustomStatus(info, fmt) {
  /** @type {Record<string, string>} */
  const vals = {
    model: info.model, context: info.context.join(" · "), limits: info.limits.join(" · "),
    cost: info.cost.join(" · "), mode: info.mode, other: info.other.join(" · "),
    folder: info.folder, host: info.host,
  };
  const text = fmt.replace(/\{(model|context|limits|cost|mode|other|folder|host)\}/g, (_, k) => vals[String(k)] || "")
    .replace(/(?:\s*[·|•\-–—/]\s*){2,}/g, " · ").replace(/^\s*[·|•\-–—/]\s*|\s*[·|•\-–—/]\s*$/g, "").replace(/\s{2,}/g, " ").trim();
  return text ? [{ text, cls: "" }] : [];
}

/** @typedef {{ model?: boolean; mode?: boolean; folder?: boolean; effort?: boolean; planner?: boolean; executor?: boolean }} ToolbarShown */
/** @param {Element | null | undefined} el */
const toolbarBtnVisible = (el) => Boolean(el && !(/** @type {HTMLElement} */ (el)).hidden && !el.classList?.contains("mobhide"));

/** @param {HTMLElement | null} msgbar @returns {ToolbarShown} */
function toolbarShownKeys(msgbar) {
  if (!msgbar || typeof msgbar.querySelector !== "function") return {};
  return {
    model: toolbarBtnVisible(msgbar.querySelector('button[data-cmd="/model"]')),
    mode: toolbarBtnVisible(msgbar.querySelector('button[data-cmd="/mode"]')),
    folder: toolbarBtnVisible(msgbar.querySelector(".folderbtn")),
    effort: toolbarBtnVisible(msgbar.querySelector('button[data-cmd="/effort"]')),
    planner: toolbarBtnVisible(msgbar.querySelector('button[data-cmd="/planner"]')),
    executor: toolbarBtnVisible(msgbar.querySelector('button[data-cmd="/executor"]')),
  };
}

/** @param {string} text @param {ToolbarShown} skip */
function isRedundantOther(text, skip) {
  if (skip.effort && EFFORT_RE.test(text)) return true;
  if (skip.planner && /^Planner:\s*/i.test(text)) return true;
  return Boolean(skip.executor && /^Executor:\s*/i.test(text));
}

const LIST_STATUS_KEYS = new Set(["context", "limits", "cost", "other"]);
const TEXT_STATUS_KEYS = new Set(["model", "mode", "folder", "host"]);
/** @param {StatusInfo} info @param {string} key @param {ToolbarShown} skip @returns {{ text: string; cls: string }[]} */
function statusFieldItems(info, key, skip) {
  if (TEXT_STATUS_KEYS.has(key)) {
    const text = info[/** @type {"model" | "mode" | "folder" | "host"} */ (key)];
    const shown = key !== "host" && skip[/** @type {"model" | "mode" | "folder"} */ (key)];
    return text && !shown ? [{ text: key === "model" ? modelTitle(text) : text, cls: key === "model" || key === "mode" ? key : "" }] : [];
  }
  if (LIST_STATUS_KEYS.has(key)) {
    const vals = info[/** @type {"context" | "limits" | "cost" | "other"} */ (key)].filter(Boolean);
    const kept = key === "other" ? vals.filter((t) => !isRedundantOther(t, skip)) : vals;
    return kept.map((text) => ({ text, cls: "" }));
  }
  return [];
}

/** @param {StatusInfo} info @param {ToolbarShown} [skip] */
function buildStatusItems(info, skip = {}) {
  const fmt = (S.prefs.statusfmt || "").trim();
  if (fmt) return formatCustomStatus(info, fmt);
  const enabled = Array.isArray(S.prefs.statusitems) ? S.prefs.statusitems : STATUS_DEFAULTS;
  return enabled.flatMap((k) => statusFieldItems(info, k, skip));
}

/** @param {string} raw @param {string | null} target */
function trailingEffort(raw, target) {
  const words = raw.split(/\s+/), lastWord = words[words.length - 1] || "";
  const isClaude = S.sessions.find((x) => x.name === target)?.type === "claude";
  return isClaude && words.length > 1 && EFFORT_RE.test(lastWord) ? lastWord : "";
}

/** @param {string} raw */
function splitEffortSuffix(raw) {
  const m = /orchestrator/i.test(raw) ? null : MODEL_EFFORT_SUFFIX_RE.exec(raw);
  return m && { base: (m[1] || m[3] || raw).trim(), effort: m[2] || m[4] || "" };
}

/** @param {StatusInfo | null} info @param {string | null} target */
function resolveEffortVal(info, target) {
  if (!info) return { effortVal: "", modelBase: "" };
  const listed = info.other.find((p) => EFFORT_RE.test(p));
  const raw = info.model.trim();
  const suffix = splitEffortSuffix(raw);
  if (suffix) return { effortVal: listed ?? suffix.effort, modelBase: suffix.base };
  const inModel = listed === undefined ? trailingEffort(raw, target) : "";
  return { effortVal: listed ?? inModel, modelBase: inModel ? raw.split(/\s+/).slice(0, -1).join(" ") : raw };
}

/** @param {StatusInfo | null} info @param {string} effortVal */
const hasRingDetails = (info, effortVal) => Boolean(info && (
  info.context.length || info.limits.length || info.cost.length
  || info.folder || info.host || info.other.some((v) => v !== effortVal)
));

/** @param {HTMLElement | null} ring @param {StatusInfo | null} info @param {string} effortVal */
function applyStatusRing(ring, info, effortVal) {
  if (!ring) return;
  ring.hidden = !hasRingDetails(info, effortVal);
  if (ring.hidden || !info) return;
  const pct = parseContextPct(info.context), circ = 2 * Math.PI * 7.5;
  const fill = pct == null ? 0.08 : Math.max(0.04, pct / 100);
  const fg = /** @type {SVGElement | null} */ (ring.querySelector(".sring-fg"));
  if (fg) { fg.style.strokeDasharray = circ.toFixed(2); fg.style.strokeDashoffset = (circ * (1 - fill)).toFixed(2); }
  const level = pct ?? -1;
  ring.classList.toggle("warn", level >= 70 && level < 90);
  ring.classList.toggle("danger", level >= 90);
  ring.title = [...info.context, ...info.limits, ...info.cost].join(" · ") || "Context and usage";
}

/** @param {HTMLElement | null} btn @param {string} text @param {string} title @param {string | null} [raw] */
function setCmdBtn(btn, text, title, raw = null) {
  if (!btn) return;
  if (raw !== null) btn.dataset.raw = raw;
  const cur = btn.firstElementChild;
  if (cur?.classList?.contains("mbtxt")) cur.textContent = text;
  else if (typeof btn.replaceChildren === "function") btn.replaceChildren(h("span", { class: "mbtxt" }, text));
  else btn.textContent = text;
  btn.title = title;
}

/** @param {string} effortVal */
const effortDisplay = (effortVal) => EFFORT_LABELS[effortVal.toLowerCase()] || (effortVal ? effortVal[0].toUpperCase() + effortVal.slice(1) : "Effort");

/** @param {StatusInfo | null} info @param {RegExp} re */
const roleStatusVal = (info, re) => {
  const hit = info?.other.find((p) => re.test(p));
  return hit ? hit.replace(re, "").trim() : "";
};

/** @param {Session | null | undefined} s */
function folderPathOf(s) {
  if (!s) return S.prefs.folder || "~/work";
  return s.folder || s.cwd || s.project || S.prefs.folder || "~/work";
}

/** @param {Session | null | undefined} s @param {string} shown @param {boolean} wt */
function folderTitle(s, shown, wt) {
  if (!s?.draft) return `Folder: ${shown} — click to change project folder or start a new chat elsewhere`;
  return `Folder: ${shown}${wt ? " (new Git worktree)" : ""} — click to change before starting`;
}

/** @param {HTMLElement | null} btn @param {string | null} target */
function applyFolderButton(btn, target) {
  if (!btn) return;
  const s = target ? S.sessions.find((x) => x.name === target) : null;
  const shown = folderPathOf(s);
  const leaf = shown.replace(/[\\/]+$/, "").split(/[\\/]/).pop() || shown;
  const wt = Boolean(s?.draft && s.worktree);
  setCmdBtn(btn, wt ? `${leaf} (wt)` : leaf, folderTitle(s, shown, wt));
  btn.classList.toggle("picked", Boolean(s?.draft && (s.cwd || s.worktree)));
}

/** @param {HTMLElement | null} btn @param {string | null} target */
function applyBrainButton(btn, target) {
  if (!btn) return;
  const s = target ? S.sessions.find((x) => x.name === target) : null;
  const usable = Boolean(s && (s.draft ? hostHasBrain(s.host) : typeof s.brain === "boolean")), on = Boolean(usable && s?.brain);
  btn.classList.toggle("nobrain", !usable);
  btn.setAttribute("aria-pressed", String(on));
  btn.title = on ? "Attached to your second brain: click to detach" : "Attach this chat to your second brain";
}

const ORCH_EXEC_KEY = "deck-orch-exec:";
/** The model a preset uses for a role nobody picked: the planner is in the preset's name, the executor is the last one a session reported.
 * @param {string} model @param {"Planner" | "Executor"} role */
function presetRole(model, role) {
  if (!/orchestrator/i.test(model)) return "";
  if (role === "Executor") return presetEffort(readKey(ORCH_EXEC_KEY + model));
  const name = /\((.+)\)$/.exec(modelLabel("agy", model))?.[1];
  return name ? presetEffort(`${name} (Default)`) : "";
}

/** @param {HTMLElement} msgbar @param {StatusInfo | null} info @param {"Planner" | "Executor"} role @param {string} short */
function applyRoleButton(msgbar, info, role, short) {
  const cmd = role.toLowerCase(), val = roleStatusVal(info, new RegExp(`^${role}:\\s*`, "i"));
  if (info && role === "Executor" && /, default\)$/.test(val)) writeKey(ORCH_EXEC_KEY + info.model, val);
  const unset = info ? `${short}: ${presetRole(info.model, role) || "Default"}` : role;
  setCmdBtn(msgbar.querySelector(`button[data-cmd="/${cmd}"]`), val ? `${short}: ${val}` : unset, val ? `${role}: ${val}` : `Choose ${cmd} model`, val);
}

/** @param {string} base */
const modelBtnText = (base) => modelTitle(base) || "Model";

/** @param {StatusInfo | null} info @param {{ msgbar: HTMLElement | null; ring: HTMLElement | null; folderBtn: HTMLElement | null; target: string | null }} els */
function applyStatusButtons(info, { msgbar, ring, folderBtn, target }) {
  const { effortVal, modelBase } = resolveEffortVal(info, target);
  const rawModel = info?.model || "", rawMode = info?.mode || "", eff = effortDisplay(effortVal);
  if (msgbar) {
    setCmdBtn(msgbar.querySelector('button[data-cmd="/model"]'), modelBtnText(modelBase), rawModel ? `Model: ${rawModel}` : "Choose model", rawModel);
    setCmdBtn(msgbar.querySelector('button[data-cmd="/effort"]'), eff, effortVal ? `Effort: ${eff}` : "Choose effort", effortVal);
    applyRoleButton(msgbar, info, "Planner", "Plan");
    applyRoleButton(msgbar, info, "Executor", "Exec");
    setCmdBtn(msgbar.querySelector('button[data-cmd="/mode"]'), rawMode || "Mode", rawMode ? `Permission mode: ${rawMode}` : "Choose permission mode");
  }
  applyFolderButton(folderBtn, target);
  applyStatusRing(ring, info, effortVal);
}

/** @type {Map<string, ChatView>} */
const chatCache = new Map();
const chatKeep = () => (wide.matches ? 12 : 4);
const CHAT2_SESS_KEY = "deck-chat2-session";
let chatShell = false;
let swappingChats = false;
/** @type {HTMLElement | null} */
let stackEl = null;
const chatStack = () => (stackEl ||= h("div", { id: "chatstack" }));

/** @param {ChatEl} box */
function cancelChatScroll(box) {
  if (box._scrollRaf) { cancelAnimationFrame(box._scrollRaf); box._scrollRaf = 0; }
  box._scrollTarget = null;
}

/** @param {ChatEl} box @param {number} [frames] */
function chatToEnd(box, frames = 3) {
  cancelChatScroll(box);
  box.scrollTop = box.scrollHeight;
  box._scrollTarget = box.scrollTop;
  if (!frames) return;
  box._scrollRaf = requestAnimationFrame(() => {
    box._scrollRaf = 0;
    if (box._scrollTarget == null || Math.abs(box.scrollTop - box._scrollTarget) > 2) return;
    if (box.scrollHeight - box.scrollTop - box.clientHeight > 2) chatToEnd(box, frames - 1);
  });
}

class ChatPane {
  /** @param {"main" | "chat2"} id */
  constructor(id) {
    this.id = id;
    /** @type {ChatView | null} */
    this.view = null;
    this.name = "";
    /** @type {StatusInfo | null} */
    this.lastStatusInfo = null;
    this.latestBtn = h("button", {
      type: "button", class: "tolatest", hidden: "",
      "aria-label": "Go to the newest message", title: "Go to the newest message",
      onclick: () => { if (this.view) chatToEnd(/** @type {ChatEl} */ (this.view.box)); },
    }, "↓");
  }
  barEl() { return $(this.id === "main" ? "#agentbar" : "#chat2bar"); }
  msgbarEl() { return $(this.id === "main" ? "#msgbar" : "#chat2say .msgbar"); }
  ringEl() { return $(this.id === "main" ? "#statusring" : "#chat2statusring"); }
  brainEl() { return $(this.id === "main" ? "#brainbtn" : "#chat2brainbtn"); }
  folderEl() { return $(this.id === "main" ? "#folderbtn" : "#chat2folderbtn"); }
  sayEl() { return $(this.id === "main" ? "#say" : "#chat2say"); }
  stopEl() { return $(this.id === "main" ? "#stopbtn" : "#chat2stop"); }
  targetName() { return this.id === "main" ? S.attached : this.name; }

  syncToLatest() {
    const b = this.view?.box;
    this.latestBtn.hidden = !b || b.scrollHeight - b.scrollTop - b.clientHeight < 120;
  }

  syncWorking() {
    const working = Boolean(this.view?.working);
    const w = this.id === "chat2" ? $("#chat2working") : null, stop = this.stopEl();
    if (w) w.hidden = !working;
    if (stop) stop.hidden = !working;
    this.sayEl()?.classList.toggle("working", working);
  }

  syncToolbar() {
    applyBrainButton(this.brainEl(), this.targetName());
    if (this.id === "main") { placeHarness(); return; }
    const msgbar = this.msgbarEl();
    if (!msgbar) return;
    const curType = S.sessions.find((x) => x.name === this.name)?.type || "";
    const isOrch = curType === "agy" && Boolean(this.view?.orchestrator);
    syncToolbarVisibility(msgbar.querySelectorAll(".chatonly:not(.statusring)"), Boolean(this.view), curType, isOrch);
  }

  toolbarRepeatsStatus() {
    if (!wide.matches) return false;
    return this.id === "chat2" || (Boolean($("#term")?.classList.contains("chat")) && !$("#say")?.hidden);
  }

  /** @param {HTMLElement} bar @param {StatusInfo | null} info */
  paintStatusBar(bar, info) {
    bar.dataset.model = info?.model || "";
    const skip = this.toolbarRepeatsStatus() ? toolbarShownKeys(this.msgbarEl()) : {};
    const items = info && S.prefs.statusbar !== false ? buildStatusItems(info, skip) : [];
    bar.hidden = !items.length;
    if (items.length) bar.replaceChildren(...items.map((x) => h("span", { class: x.cls ? `fpart ${x.cls}` : "fpart" }, x.text)));
  }

  /** @param {EventOf<"status"> | null} ev */
  renderStatus(ev) {
    const target = this.targetName(), active = this.id === "main" || Boolean(this.view);
    const info = ev && active ? classifyStatus(ev, target) : null;
    this.lastStatusInfo = info;
    applyStatusButtons(info, { msgbar: this.msgbarEl(), ring: this.ringEl(), folderBtn: this.folderEl(), target });
    this.syncToolbar();
    const bar = this.barEl();
    if (bar) this.paintStatusBar(bar, info);
  }

  parkView() {
    const v = this.view;
    if (!v) return;
    const box = /** @type {ChatEl} */ (v.box);
    v.atEnd = box.scrollHeight - box.scrollTop - box.clientHeight < 60;
    v.scroll = box.scrollTop;
    box._atEnd = v.atEnd;
    box.classList.add("parked");
    v.stepsEl.remove();
    v.btwEl.remove();
    if (this.id === "main") {
      v.status.remove();
      S.chatView = null;
    } else if (v !== S.chatView) {
      chatStack().append(box);
    }
    this.view = null;
  }

  /** @param {ChatView} v */
  restoreScroll(v) {
    const box = /** @type {ChatEl} */ (v.box);
    const go = () => { if (v.atEnd && S.prefs.chatjump !== false) chatToEnd(box); else box.scrollTop = v.scroll; };
    go();
    this.syncToLatest();
    requestAnimationFrame(() => { if (this.view !== v) return; go(); this.syncToLatest(); });
  }
}

const mainPane = new ChatPane("main");
const sidePane = new ChatPane("chat2");
const ALL_PANES = [mainPane, sidePane];
function syncBrainButtons() {
  for (const p of ALL_PANES) {
    const btn = p.brainEl();
    if (!btn) continue;
    applyBrainButton(btn, p.targetName());
    btn.hidden = !p.view || btn.classList.contains("nobrain");
  }
}

/** @param {ChatView | null} [v] */
const statusInfo = (v = null) => (v && v === sidePane.view ? sidePane.lastStatusInfo : mainPane.lastStatusInfo);
function refreshStatusBar() {
  const v = chatShown();
  if (v?.lastStatus) mainPane.renderStatus(v.lastStatus);
  else if (S.prefs.statusbar === false) { const bar = $("#agentbar"); if (bar) bar.hidden = true; }
  if (sidePane.view) sidePane.renderStatus(sidePane.view.lastStatus || null);
}

/** @param {ChatView} v */
const paneOfView = (v) => ALL_PANES.find((p) => p.view === v) || null;
const chatShown = () => (chatShell && S.chatView && $("#term")?.contains(S.chatView.box) && !S.chatView.box.classList.contains("parked") ? S.chatView : null);

function parkChat() { mainPane.parkView(); }

/** @param {ChatView} v */
function closeChatRecord(v) {
  clearTimeout(v.copyTimer);
  clearTimeout(v.reconnectTimer);
  v.socket = closeSocket(v.socket);
  v.box.remove();
  v.stepsEl.remove();
  v.btwEl.remove();
}

/** @param {string} name */
function evictChat(name) {
  if (sidePane.name === name) { detachChat2(); sidePane.name = ""; }
  const v = chatCache.get(name);
  if (!v) return;
  closeChatRecord(v);
  chatCache.delete(name);
  sessionAttaches.delete(name);
  if (S.pane.k === "chat2") syncChat2Picker();
}

/** @param {ChatEl} box */
function bindChatBoxEvents(box) {
  for (const ev of ["wheel", "touchstart"]) box.addEventListener(ev, () => cancelChatScroll(box), { passive: true });
  box._atEnd = true; box._w = box._h = 0;
  box.addEventListener("scroll", () => {
    if (box.classList.contains("parked")) return;
    if (box.clientWidth === box._w && box.clientHeight === box._h) box._atEnd = box.scrollHeight - box.scrollTop - box.clientHeight < 60;
    for (const p of ALL_PANES) if (p.view?.box === box) p.syncToLatest();
  }, { passive: true });
  const cool = () => { box._hot = ""; box.querySelector(":scope > .cturnacts.hot")?.classList.remove("hot"); };
  box.addEventListener("pointerover", (e) => {
    const part = /** @type {HTMLElement | null} */ (/** @type {Element | null} */ (e.target)?.closest(".chatlog > *"));
    if (!part) return;
    const n = part.dataset.turn || part.dataset.acts || part.dataset.for || "";
    if (n === box._hot) return;
    cool();
    box._hot = n;
    if (n) box.querySelector(`:scope > .cturnacts[data-acts="${n}"]`)?.classList.add("hot");
  });
  box.addEventListener("pointerleave", cool);
  if (typeof ResizeObserver === "function") {
    new ResizeObserver(() => {
      const first = !box._w;
      box._w = box.clientWidth; box._h = box.clientHeight;
      const active = ALL_PANES.some((p) => p.view?.box === box);
      if (!first && box._atEnd && active && !box.classList.contains("parked")) chatToEnd(box);
    }).observe(box);
  }
}

/** @param {string} name @returns {ChatView} */
function chatViewFor(name) {
  let v = chatCache.get(name);
  if (!v) {
    const box = /** @type {ChatEl} */ (h("div", { class: "chatlog" }));
    bindChatBoxEvents(box);
    const status = h("div", { class: "chatstatus", hidden: "" },
      h("span", { class: "chatspin" }, h("i", { class: "dot", "aria-hidden": "true" }), h("span", { class: "spintext" }, "Working…")),
      h("button", {
        type: "button",
        onclick: () => { sendConnected(v, { t: "abort" }); },
      }, "Stop"));
    v = {
      name, box, status, stepsEl: h("div", { class: "chatsteps", hidden: "" }),
      btwEl: h("div", { class: "chatbtw", hidden: "", role: "region", "aria-label": "Side question" }),
      steps: [], stepsShut: true, stepsExpanded: false, btws: [], btwIdx: -1, orchestrator: false, userHistory: [],
      msgs: new Map(), tools: new Map(), outbox: [], pendingStart: null, socket: null, scroll: 0, atEnd: true,
    };
    deckContextBlock(v);
  }
  chatCache.delete(name);
  chatCache.set(name, v);
  for (const [n, old] of chatCache) {
    if (chatCache.size <= chatKeep()) break;
    if (old === mainPane.view || old === sidePane.view) continue;
    closeChatRecord(old);
    chatCache.delete(n);
  }
  return v;
}

/** @param {HTMLElement} after @param {HTMLElement} el */
const placeAfter = (after, el) => { if (el.previousElementSibling !== after) after.after(el); };

/** @param {HTMLElement} stack @param {ChatView} v */
function syncChatStack(stack, v) {
  const keep = new Set([...chatCache.values()].filter((x) => x !== sidePane.view).map((x) => x.box));
  for (const el of [...stack.children]) if (!keep.has(/** @type {HTMLElement} */ (el)) && el !== mainPane.latestBtn) el.remove();
  if (mainPane.latestBtn.parentNode !== stack) stack.append(mainPane.latestBtn);
  for (const box of keep) {
    if (box.parentNode !== stack) stack.append(box);
    box.classList.toggle("parked", box !== v.box);
  }
}

/** @param {ChatView} v */
function mountMainShell(v) {
  const t = $("#term"), stack = chatStack(), keybar = $(".keybar"), say = $("#say"), bar = $("#agentbar");
  if (!t) return;
  if (stack.parentNode !== t || t.firstElementChild !== stack) t.prepend(stack);
  const allowed = new Set([stack, v.status, v.stepsEl, v.btwEl, keybar, say, bar, projBar]);
  for (const el of [...t.children]) if (!allowed.has(/** @type {HTMLElement} */ (el))) el.remove();
  if (projBar.parentNode !== t) t.append(projBar);
  syncChatStack(stack, v);
  placeAfter(stack, v.status); placeAfter(v.status, v.stepsEl); placeAfter(v.stepsEl, v.btwEl);
  if (keybar && say && v.btwEl.nextElementSibling !== keybar) v.btwEl.after(keybar, say);
}

/** @param {string} prevLeft @param {string} name */
function syncSideAfterMainAttach(prevLeft, name) {
  if (S.pane.k !== "chat2") return;
  const canFill = !swappingChats && !sidePane.name && prevLeft && prevLeft !== name
    && !isDraft(prevLeft) && S.sessions.some((s) => s.name === prevLeft && s.chat);
  if (canFill) attachChat2(prevLeft);
  else syncChat2Picker();
}

/** @param {string} name */
function prepareMainSlot(name) {
  if (S.pane.k === "chat2" && sidePane.name === name) { detachChat2(); sidePane.name = ""; }
  if (S.chatView) parkChat();
  else S.ws = closeSocket(S.ws);
}

/** @param {string} name */
function mountMainView(name) {
  const prevLeft = S.chatView?.name || "";
  prepareMainSlot(name);
  const v = chatViewFor(name);
  mainPane.view = S.chatView = v; mainPane.name = name;
  S.ws = v.socket && v.socket.readyState < 2 ? v.socket : null;
  chatShell = true;
  $("#term")?.classList.add("chat");
  mountMainShell(v);
  mainPane.renderStatus(v.lastStatus || null);
  mainPane.syncWorking(); renderLiveSteps(v); renderBtw(v); renderAttached();
  const say = $("#say"); if (say) say.hidden = false;
  placeHarness(); void loadShelf(); renderProjBar(); refreshBars(false);
  mainPane.restoreScroll(v); syncSideAfterMainAttach(prevLeft, name);
}

/** @param {string} name */
function attachChat(name) {
  if (S.term) detach();
  if (S.chatView?.name !== name) mountMainView(name);
  connectChat(name);
}

const chatStore = (() => {
  /** @type {Promise<IDBDatabase> | null} */
  let db = null;
  const open = () => (db ||= new Promise((ok, fail) => {
    const r = indexedDB.open("deck-chats", 1);
    r.onupgradeneeded = () => r.result.createObjectStore("chats");
    r.onsuccess = () => ok(r.result);
    r.onerror = () => { db = null; fail(r.error || new Error("idb open failed")); };
  }));
  /** @param {IDBTransactionMode} mode @param {(s: IDBObjectStore) => IDBRequest} fn @returns {Promise<unknown>} */
  const run = async (mode, fn) => {
    const d = await open();
    return /** @type {Promise<unknown>} */ (new Promise((ok, fail) => {
      const t = d.transaction("chats", mode), req = fn(t.objectStore("chats"));
      t.oncomplete = () => ok(/** @type {unknown} */ (req.result));
      t.onerror = () => fail(t.error || new Error("idb tx failed"));
    }));
  };
  return {
    /** @param {string} k @returns {Promise<{ log?: string; seen?: number; batches?: string[] } | null>} */
    get: (k) => run("readonly", (s) => s.get(k)).then((r) => /** @type {{ log?: string; seen?: number; batches?: string[] } | null} */ (r ?? null)).catch(() => null),
    /** @param {string} k @param {unknown} v */
    put: (k, v) => run("readwrite", (s) => s.put(v, k)).catch(() => null),
    /** @param {string} k */
    del: (k) => run("readwrite", (s) => s.delete(k)).catch(() => null),
    /** @returns {Promise<string[]>} */
    keys: () => run("readonly", (s) => s.getAllKeys()).then((r) => (Array.isArray(r) ? r.map(String) : [])).catch(() => []),
  };
})();
const CHAT_COPY_MAX = 25 * 1024 * 1024;
const CLEAR_BATCH = /^\[\{"t":\s*"clear"/;
/** @param {string[]} bs */
const joinBatches = (bs) => `[${bs.map((b) => b.slice(1, -1)).filter((b) => b.trim()).join(",")}]`;

/** @param {ChatView} v @param {string} batch */
function keepChat(v, batch) {
  if (CLEAR_BATCH.test(batch)) { v.copy = []; v.copySize = 0; }
  if (!v.copy) return;
  v.copy.push(batch);
  v.copySize = (v.copySize || 0) + batch.length;
  clearTimeout(v.copyTimer);
  v.copyTimer = setTimeout(() => {
    if (!v.copy) return;
    if ((v.copySize || 0) > CHAT_COPY_MAX) { void chatStore.del(v.name); v.copy = null; return; }
    if (v.copy.length > 1) v.copy = [joinBatches(v.copy)];
    void chatStore.put(v.name, { log: v.log, seen: v.seen, batches: v.copy, at: Date.now() });
  }, 1500);
}

/** @param {ChatView} v */
async function restoreChat(v) {
  const rec = await chatStore.get(v.name);
  if (!rec?.batches?.length || v.log || !CLEAR_BATCH.test(rec.batches[0])) return;
  const joined = joinBatches(rec.batches);
  drawChatBatch(v, joined, v === mainPane.view || v === sidePane.view);
  v.copy = [joined];
  v.copySize = joined.length;
}

let copiesPruned = 0;
async function pruneChatCopies() {
  if (Date.now() - copiesPruned < 60000 || !S.hostsSeen.length) return;
  copiesPruned = Date.now();
  const live = new Set(S.sessions.map((s) => s.name));
  const answered = new Set(S.hostsSeen.filter((x) => x.online === true).map((x) => x.name));
  for (const k of await chatStore.keys()) if (answered.has(hostOf(k)) && !live.has(k)) void chatStore.del(k);
}

/** @param {Session} d @param {string} model */
function draftEffort(d, model) {
  const raw = d.effort || (MODEL_EFFORT_SUFFIX_RE.test(model) ? "" : S.prefs.effort?.[d.type] || "");
  if (!raw) return "";
  const supported = modelEfforts(d.type, model, hostBase(d.host));
  return !supported.length || supported.includes(raw.toLowerCase()) ? raw : "";
}

/** @param {string} modelId */
function agyRoleLabel(modelId) {
  return modelLabel("agy", modelId).replace(/^(?:Gemini(?:\s+4)?|Claude)\s+/i, "").trim() || modelId;
}

function draftRoleParts() {
  const orch = S.prefs.agy_orchestrator;
  if (!orch) return [];
  const out = [];
  if (orch.planner) out.push(`plan: ${agyRoleLabel(orch.planner)}`);
  if (orch.executor) out.push(`exec: ${agyRoleLabel(orch.executor)}`);
  return out;
}

/** @param {Session} d @param {string} model @param {boolean} isOrch */
function draftStatusParts(d, model, isOrch) {
  const label = model || AGENT_NAME[d.type] || d.type;
  if (isOrch) return [label, ...draftRoleParts()];
  const effort = draftEffort(d, model);
  return effort ? [label, effort] : [label];
}

/** @param {Session} d @param {string} model @returns {EventOf<"status">} */
function draftStatusEvent(d, model) {
  const isOrch = d.type === "agy" && /orchestrator/i.test(model);
  /** @type {EventOf<"status">} */
  const ev = { t: "status", parts: draftStatusParts(d, model, isOrch), ...(isOrch ? { orchestrator: true } : {}) };
  if (d.type && d.type !== "pi") ev.mode = S.prefs.yolo ? "yolo" : "ask";
  return ev;
}

/** @param {string} name */
function renderDraftStatus(name) {
  const d = getDraft(name);
  if (!d) return;
  const ev = draftStatusEvent(d, d.model || S.prefs.model?.[d.type] || "");
  const v = chatCache.get(name);
  if (v) { v.lastStatus = ev; v.orchestrator = Boolean(ev.orchestrator); }
  ALL_PANES.filter((p) => p.view?.name === name).forEach((p) => p.renderStatus(ev));
}

/** @param {ChatView | null} v @param {string} text */
function showOptimisticSending(v, text) {
  if (!v || !text || text.trim().startsWith("/")) return null;
  if (v.box.querySelector(".cask button, .cask input.cother")) return null; // the text answers the open question
  const [said, rest] = splitAttached(stripMentionNote(text));
  const el = h("div", { class: "cmsg user cqueued csending", "data-local": "1", "data-raw": text },
    h("span", {}, said), attachedFold(rest),
    h("div", { class: "qacts" }, h("span", { class: "qnote" }, "Sending…")));
  v.box.append(el);
  if (paneOfView(v)) chatToEnd(/** @type {ChatEl} */ (v.box));
  return el;
}

/** @param {ChatView | null} v @param {boolean} on */
function setOptimisticWorking(v, on) {
  if (!v) return;
  v.working = Boolean(on);
  v.status.hidden = !v.working;
  paneOfView(v)?.syncWorking();
}

/** @param {ChatView | null} v */
function flushChatOutbox(v) {
  if (!v?.outbox.length || v.socket?.readyState !== 1) return;
  while (v.outbox.length && v.socket.readyState === 1) v.socket.send(JSON.stringify(v.outbox.shift()));
}

/** @param {ChatView | null | undefined} v @param {OutMsg} msg */
function sendConnected(v, msg) {
  if (v?.socket?.readyState !== 1) { toast("Chat not connected yet"); return false; }
  v.socket.send(JSON.stringify(msg));
  return true;
}

/** @param {ChatView | null} v @param {OutMsg} payload */
function queueChatPayload(v, payload) {
  if (!v) return false;
  if (v.socket?.readyState === 1) {
    v.socket.send(JSON.stringify(payload));
  } else {
    if (S.sessions.find((x) => x.name === v.name)?.offline) return false;
    v.outbox.push(payload);
    if (!isDraft(v.name)) connectChat(v.name);
  }
  if (payload.t === "say" && payload.d) showOptimisticSending(v, payload.d);
  return true;
}

/** @param {string} draftName @param {string} realFull */
function renameCachedView(draftName, realFull) {
  const v = chatCache.get(draftName) || null;
  if (v) { chatCache.delete(draftName); v.name = realFull; v.restored = true; chatCache.set(realFull, v); }
  return v;
}

/** @param {string} draftName @param {string} realFull @param {Session | null} row */
function migrateDraftChat(draftName, realFull, row) {
  const v = renameCachedView(draftName, realFull);
  const wasAttached = S.attached === draftName;
  const wasRight = sidePane.name === draftName || sidePane.view === v;
  if (wasAttached) { S.attached = realFull; mainPane.name = realFull; saveState({ [sessionKey()]: realFull }); }
  if (wasRight) { sidePane.name = realFull; saveChat2State(); }
  migrateComposerKey(draftName, realFull);
  dropDraft(draftName, !row);
  if (row) upsertSession(row, hostOf(realFull));
  if (wasAttached || wasRight || v?.outbox.length) connectChat(realFull);
  if (wasRight) syncChat2Picker();
  return v;
}

/** @param {ChatView} v @param {string} name */
function scheduleChatReconnect(v, name) {
  if (S.view !== "term" || document.visibilityState !== "visible") return;
  if (mainPane.view === v && S.attached === name) {
    S.reconnectTimer = setTimeout(() => void restoreTerminal(), 1500);
  } else if (sidePane.view === v && S.pane.k === "chat2") {
    clearTimeout(v.reconnectTimer);
    v.reconnectTimer = setTimeout(() => { if (sidePane.view === v && S.pane.k === "chat2") connectChat(name); }, 1500);
  }
}

/** @param {ChatView} v @param {string} name */
function openChatSocket(v, name) {
  clearTimeout(v === S.chatView ? S.reconnectTimer : v.reconnectTimer);
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const more = v.log ? `&log=${v.log}&from=${v.seen || 0}` : "";
  const socket = new WebSocket(`${proto}://${location.host}${wsPath(name)}?mode=chat&compact=1${more}`);
  v.socket = socket;
  if (S.chatView === v) S.ws = socket;
  socket.onopen = () => { if (v.socket === socket) flushChatOutbox(v); };
  socket.onmessage = (e) => {
    if (v.socket !== socket) return;
    const raw = String(e.data);
    drawChatBatch(v, raw, Boolean(paneOfView(v)));
    keepChat(v, raw);
  };
  socket.onclose = () => {
    if (v.socket !== socket) return;
    v.socket = null;
    if (S.ws === socket) S.ws = null;
    scheduleChatReconnect(v, name);
  };
}

/** @param {string} name */
function connectChat(name) {
  const v = chatCache.get(name);
  if (!v || v.restoring || (v.socket && v.socket.readyState < 2)) return;
  if (isDraft(name)) { v.restored = true; renderDraftStatus(name); return; }
  if (!v.restored) {
    v.restored = v.restoring = true;
    void restoreChat(v).catch(() => null).finally(() => { v.restoring = false; if (chatCache.get(name) === v) connectChat(name); });
    return;
  }
  openChatSocket(v, name);
}

let chatBatch = false;
/** @type {Set<ChatEl> | null} */
let liveDirty = null;

/** @param {ChatView} v @param {ChatEvent[]} evs */
function trackBatchSeen(v, evs) {
  /** @type {Map<string, number>} */
  const last = new Map();
  /** @type {Map<string, number>} */
  const lastTool = new Map();
  let lastStatus = -1, lastSteps = -1, hasState = false;
  evs.forEach((ev, i) => {
    if (ev.t === "sync") { v.seen = ev.seen; return; }
    if (ev.t === "msg") last.set(ev.m, i);
    else if (ev.t === "tool_end") lastTool.set(ev.id, i);
    else if (ev.t === "status") lastStatus = i;
    else if (ev.t === "steps") lastSteps = i;
    else if (ev.t === "state") hasState = true;
    if (ev.t === "clear" && ev.log) { v.log = ev.log; v.seen = 0; }
    v.seen = (v.seen || 0) + 1;
  });
  return { last, lastTool, lastStatus, lastSteps, hasState };
}

const BTW_EVENTS = new Set(["btw", "btw_delta", "btw_dismiss", "clear"]);

/** @param {string} data @returns {ChatEvent[]} */
function parseEvents(data) {
  const raw = /** @type {unknown} */ (JSON.parse(data));
  return /** @type {ChatEvent[]} */ (raw);
}

/** @param {ChatEvent} ev @param {number} i @param {ReturnType<typeof trackBatchSeen>} idx */
function shouldSkipBatchEvent(ev, i, idx) {
  if (ev.t === "tool_end") return idx.lastTool.get(ev.id) !== i;
  if (ev.t === "status") return i !== idx.lastStatus;
  return ev.t === "steps" && i !== idx.lastSteps;
}

/** @param {ChatEl} b */
function pinQueuedToEnd(b) {
  for (const q of b.querySelectorAll(".cqueued")) if (q !== b.lastElementChild) b.append(q);
}

/** @param {ChatView} v @param {ChatEvent[]} evs @param {boolean} shown */
function syncBatchBars(v, evs, shown) {
  if (!shown) return;
  if (evs.length > 20 || evs.some((ev) => ev.t === "clear")) refreshBars(true, v);
  else if (v.turn) turnBar(v.turn, v);
}

/** @param {ChatView} v @param {ChatEvent[]} evs @param {ReturnType<typeof trackBatchSeen>} idx @param {{ shown: boolean; stick: boolean }} opts */
function finishChatBatch(v, evs, idx, { shown, stick }) {
  const b = /** @type {ChatEl} */ (v.box);
  if (v.turn) finalizeTurnActs(v, v.turn);
  pinQueuedToEnd(b);
  if (idx.hasState) { paneOfView(v)?.syncWorking(); renderLiveSteps(v); }
  if (evs.some((ev) => BTW_EVENTS.has(ev.t))) renderBtw(v);
  foldOldSteps(b);
  syncBatchBars(v, evs, shown);
  if (shown && stick) chatToEnd(b);
  if (shown) paneOfView(v)?.syncToLatest();
}

/** @param {ChatView} v @param {string} data @param {boolean} shown */
function drawChatBatch(v, data, shown) {
  const b = /** @type {ChatEl} */ (v.box);
  const stick = b.scrollHeight - b.scrollTop - b.clientHeight < 60;
  const evs = parseEvents(data);
  const idx = trackBatchSeen(v, evs);
  chatBatch = true;
  liveDirty = new Set();
  try {
    evs.forEach((ev, i) => {
      // A later snapshot replaces the text, but the first delta owns the position and turn.
      if (ev.t === "delta" && (idx.last.get(ev.m) ?? -1) > i) {
        if (!v.msgs.has(ev.m)) chatEvent(v, { t: "msg", m: ev.m });
        return;
      }
      if (shouldSkipBatchEvent(ev, i, idx)) return;
      chatEvent(v, ev.t === "msg" && idx.last.get(ev.m) !== i ? { t: "msg", m: ev.m } : ev);
    });
    for (const blk of liveDirty) if (blk.isConnected) renderLiveProse(blk);
  } finally { chatBatch = false; liveDirty = null; }
  finishChatBatch(v, evs, idx, { shown, stick });
}

/** @param {ChatView} v @param {string} m */
function chatMsg(v, m) {
  let el = v.msgs.get(m);
  if (!el) {
    el = h("div", { class: "cmsg agent" });
    v.msgs.set(m, el);
    v.box.append(el);
  }
  return /** @type {ChatEl} */ (el);
}

const TOOL_KEYS = ["command", "CommandLine", "pattern", "Query", "path", "file_path", "Path", "TargetFile", "SearchPath", "DirectoryPath", "url", "Url", "query", "Prompt", "Message"];
const OLD_KEYS = ["old_string", "oldText", "old_str", "Target"];
const NEW_KEYS = ["new_string", "newText", "new_str", "Replacement"];
const HIDE_ARGS = new Set(["description", "toolSummary", "WaitMsBeforeAsync", "BypassSandbox", "IsDaemon", "Overwrite", "Append", "ArtifactMetadata", "edits", "Edits", "replace_all", ...OLD_KEYS, ...NEW_KEYS]);

/** @param {Record<string, unknown>} args */
const toolKey = (args) => TOOL_KEYS.find((k) => typeof args[k] === "string" && args[k].trim());
/** @param {Record<string, unknown>} args @returns {unknown[] | null} */
const editList = (args) => {
  const raw = args.edits ?? args.Edits;
  return Array.isArray(raw) ? Array.from(raw, (x) => /** @type {unknown} */ (x)) : null;
};
/** @param {Record<string, unknown>} args */
const cmdOf = (args) => {
  if (typeof args.command === "string") return args.command;
  return typeof args.CommandLine === "string" ? args.CommandLine : "";
};
/** @param {unknown} o @param {string[]} keys */
const pickStr = (o, keys) => (o && typeof o === "object" ? keys.map((k) => /** @type {Record<string, unknown>} */ (o)[k]).find((v) => typeof v === "string") : undefined);

/** @param {Record<string, unknown>} args */
function toolArg(args) {
  const k = toolKey(args);
  if (k && typeof args[k] === "string") return args[k];
  if (Array.isArray(args.todos)) return `${args.todos.length} items`;
  const s = Object.entries(args).find(([key, v]) => key !== "description" && key !== "toolSummary" && typeof v === "string" && v.trim());
  return s && typeof s[1] === "string" ? s[1] : JSON.stringify(args);
}

/** @param {Record<string, unknown>} args @param {Set<string>} hide */
function toolArgEntries(args, hide) {
  const main = toolKey(args);
  /** @type {HTMLElement[]} */
  const out = [];
  for (const [k, v] of Object.entries(args)) {
    if (hide.has(k) || k === main) continue;
    const s = typeof v === "string" ? v : JSON.stringify(v, null, 2);
    out.push(s.includes("\n") ? h("div", { class: "ckv" }, h("span", {}, k), h("pre", {}, s)) : h("div", { class: "ckv" }, h("span", {}, k), " ", s));
  }
  return out;
}

/** @param {Record<string, unknown>} args */
function toolBody(args) {
  /** @type {HTMLElement[]} */
  const out = [];
  const hide = new Set(HIDE_ARGS);
  const cmd = cmdOf(args);
  if (cmd) { out.push(h("pre", { class: "ccmd" }, cmd)); hide.add("command"); hide.add("CommandLine"); }
  const edits = (editList(args) || [args]).filter((e) => pickStr(e, OLD_KEYS) !== undefined && pickStr(e, NEW_KEYS) !== undefined);
  for (const e of edits) out.push(diffPre(lineDiff(pickStr(e, OLD_KEYS) || "", pickStr(e, NEW_KEYS) || "")));
  const content = pickStr(args, ["content", "Content"]) ?? null;
  if (!edits.length && content !== null) { out.push(h("pre", {}, content)); hide.add("content"); hide.add("Content"); }
  return [...out, ...toolArgEntries(args, hide)];
}

/** @param {Record<string, unknown>} args */
function notesChange(args) {
  const name = S.prefs.notesname;
  if (!name) return false;
  const has = (/** @type {string} */ s) => s.split(/[\\/\s"';&|]+/).includes(name);
  const path = pickStr(args, ["file_path", "path", "Path", "notebook_path"]);
  const writes = Boolean(editList(args)) || ["content", "Content", "new_source", ...NEW_KEYS].some((k) => typeof args[k] === "string");
  if (path && writes) return has(path);
  const cmd = cmdOf(args);
  return Boolean(cmd && has(cmd) && /\bgit\b[^\n]*\bcommit\b|apply_patch|\*\*\* (Update|Add) File/.test(cmd));
}

/** @param {string[]} xm @param {string[]} ym */
function lcsTable(xm, ym) {
  const L = Array.from({ length: xm.length + 1 }, () => new Uint16Array(ym.length + 1));
  for (let i = xm.length - 1; i >= 0; i--) {
    for (let j = ym.length - 1; j >= 0; j--) L[i][j] = xm[i] === ym[j] ? L[i + 1][j + 1] + 1 : Math.max(L[i + 1][j], L[i][j + 1]);
  }
  return L;
}

/** @param {string[]} xm @param {string[]} ym @returns {[string, string][]} */
function lcsDiff(xm, ym) {
  if (xm.length * ym.length > 40000) return [...xm.map((l) => /** @type {[string, string]} */ (["-", l])), ...ym.map((l) => /** @type {[string, string]} */ (["+", l]))];
  const L = lcsTable(xm, ym);
  /** @type {[string, string][]} */
  const mid = [];
  let i = 0, j = 0;
  while (i < xm.length || j < ym.length) {
    if (i < xm.length && j < ym.length && xm[i] === ym[j]) { mid.push([" ", xm[i++]]); j++; }
    else if (i < xm.length && (j === ym.length || L[i + 1][j] >= L[i][j + 1])) mid.push(["-", xm[i++]]);
    else mid.push(["+", ym[j++]]);
  }
  return mid;
}

/** @param {string[]} x @param {string[]} y */
function sharedEdges(x, y) {
  let p = 0, s = 0;
  while (p < x.length && p < y.length && x[p] === y[p]) p++;
  while (s < x.length - p && s < y.length - p && x[x.length - 1 - s] === y[y.length - 1 - s]) s++;
  return [p, s];
}

/** @param {string} a @param {string} b @returns {[string, string][]} */
function lineDiff(a, b) {
  const x = a ? a.split("\n") : [], y = b ? b.split("\n") : [];
  const [p, s] = sharedEdges(x, y);
  const ctx = (/** @type {string[]} */ ls) => ls.map((l) => /** @type {[string, string]} */ ([" ", l]));
  return [
    ...(p > 2 ? [/** @type {[string, string]} */ (["@", "…"])] : []),
    ...ctx(x.slice(Math.max(0, p - 2), p)),
    ...lcsDiff(x.slice(p, x.length - s), y.slice(p, y.length - s)),
    ...ctx(x.slice(x.length - s, x.length - s + 2)),
    ...(s > 2 ? [/** @type {[string, string]} */ (["@", "…"])] : []),
  ];
}

/** @type {Record<string, string>} */
const DIFF_CLASS = { "+": "dadd", "-": "ddel", "@": "dhunk", " ": "" };
/** @param {[string, string][]} lines @param {HTMLPreElement} [pre] */
function diffPre(lines, pre = h("pre", { class: "cdiff" })) {
  pre.replaceChildren(...lines.map(([sign, l]) => h("span", { class: DIFF_CLASS[sign] || "" }, l || " ")));
  return pre;
}

/** @param {string} l */
function diffSign(l) {
  if (/^(\+\+\+|---|diff |index |@@)/.test(l)) return "@";
  return l[0] === "+" || l[0] === "-" ? l[0] : " ";
}

/** @param {HTMLElement} pre @param {string} text */
function setToolOut(pre, text) {
  pre.dataset.raw = text;
  if (pre.parentElement?.matches(".csent")) pre.parentElement.classList.toggle("unsent", !/\bsent to \S/.test(text));
  if (!/^(@@ |diff --git |\+\+\+ )/m.test(text)) { pre.classList.remove("cdiff"); pre.textContent = text; return; }
  pre.classList.add("cdiff");
  diffPre(text.replace(/\n$/, "").split("\n").map((l) => [diffSign(l), l]), /** @type {HTMLPreElement} */ (pre));
}

/** @param {ChatView} v @param {Extract<Block, { kind: "file" }>} b */
function chatFile(v, b) {
  const size = b.size ? ` (${fmtSize(b.size)})` : "";
  if (!b.file) return h("div", { class: `cfile${b.err ? " err" : ""}` }, `${b.name}${size}: ${b.err || "fetching…"}`);
  const url = route(`/api/sessions/${encodeURIComponent(v.name)}/media/${encodeURIComponent(b.file)}`);
  if (/\.(png|jpe?g|gif|webp|avif|bmp)$/i.test(b.file)) {
    return h("a", { class: "cfile", href: url, target: "_blank", rel: "noopener" }, h("img", { src: url, alt: b.name, loading: "lazy" }));
  }
  const play = /^(audio|video)\//.exec(b.mime || "")?.[1];
  if (play === "audio" || play === "video") return h(play, { class: "cfile", src: url, controls: "", preload: "metadata", title: b.name });
  return h("a", { class: "cfile", href: url, download: b.name }, `⤓ ${b.name}${size}`);
}

/** @param {string} text */
function thinkBlock(text) {
  return S.prefs.thinkopen
    ? h("div", { class: "cthink" }, h("div", {}, text))
    : h("details", { class: "cthink" }, h("summary", {}, "Thinking"), h("div", {}, text));
}

/** @type {Record<string, string>} */
const STEP_ICON = { done: "✓", in_progress: "●", pending: "○", skipped: "⊘", failed: "✕" };

/** @param {Step[]} items */
function stepsCounts(items) {
  let done = 0, skipped = 0, failed = 0;
  /** @type {string | null} */
  let active = null;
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

/** @param {Step} s */
const stepRow = (s) => h("li", { class: `cstep st-${s.status}` },
  h("span", { class: "cstepic", "aria-hidden": "true" }, STEP_ICON[s.status] || "○"),
  h("span", { class: "csteptxt" }, s.title));

/** @param {Step[]} items @param {{ open?: boolean }} [opts] */
function stepsWidget(items, { open = true } = {}) {
  const info = stepsCounts(items);
  const pct = info.total ? Math.round((100 * info.finished) / info.total) : 0;
  return h("details", { class: `csteps${info.allDone ? " alldone" : ""}`, ...(open ? { open: "" } : {}) },
    h("summary", { onclick: (/** @type {MouseEvent} */ e) => { const p = /** @type {ChatEl | null} */ (/** @type {HTMLElement} */ (e.currentTarget).parentNode); if (p) p._user = true; } },
      h("span", { class: "cstepshd" }, info.label),
      info.active ? h("span", { class: "cstepsnow" }, info.active) : "",
      h("span", { class: "cstepsbar", "aria-hidden": "true" }, h("i", { style: `width:${pct}%` }))),
    h("ol", { class: "cstepslist" }, ...items.map(stepRow)));
}

/** @param {Step[]} items @param {boolean} expanded */
function visibleStepRange(items, expanded) {
  const maxShow = 7;
  if (expanded || items.length <= maxShow) return [0, items.length];
  const pivot = items.findIndex((s) => s.status === "in_progress");
  const center = pivot >= 0 ? pivot : Math.max(0, items.findIndex((s) => s.status === "pending"));
  const start = Math.max(0, Math.min(items.length - maxShow, center - 2));
  return [start, start + maxShow];
}

/** @param {ChatView} v @param {{ label: string; active: string | null; finished: number; total: number }} info */
function liveStepsHeader(v, info) {
  const pct = Math.round((100 * info.finished) / info.total);
  return h("button", {
    type: "button", class: "chatstepshd", "aria-expanded": String(!v.stepsShut),
    title: v.stepsShut ? "Show the steps" : "Hide the steps",
    onclick: () => { v.stepsShut = !v.stepsShut; renderLiveSteps(v); },
  },
  h("span", { class: "cstepshd" }, info.label),
  info.active ? h("span", { class: "cstepsnow" }, info.active) : "",
  h("span", { class: "cstepsbar", "aria-hidden": "true" }, h("i", { style: `width:${pct}%` })),
  h("span", { class: "cstepschev", "aria-hidden": "true" }, v.stepsShut ? "▸" : "▾"));
}

/** @param {ChatView} v */
function renderLiveSteps(v) {
  const items = v.steps || [];
  if (!items.length) { v.stepsEl.hidden = true; v.stepsEl.replaceChildren(); return; }
  const info = stepsCounts(items);
  if (info.allDone && !v.working) { v.stepsEl.hidden = true; return; }
  v.stepsEl.hidden = false;
  const head = liveStepsHeader(v, info);
  if (v.stepsShut) { v.stepsEl.replaceChildren(head); return; }
  const [start, end] = visibleStepRange(items, Boolean(v.stepsExpanded));
  const moreBtn = (/** @type {string} */ label) => h("li", { class: "cstepmore" }, h("button", { type: "button", onclick: () => { v.stepsExpanded = true; renderLiveSteps(v); } }, label));
  const rows = [
    ...(start > 0 ? [moreBtn(`⋮ ${start} earlier`)] : []),
    ...items.slice(start, end).map(stepRow),
    ...(end < items.length ? [moreBtn(`⋮ ${items.length - end} more`)] : []),
  ];
  v.stepsEl.replaceChildren(head, h("ol", { class: "cstepslist" }, ...rows));
}

/** @param {HTMLElement} box */
function foldOldSteps(box) {
  const cards = [...box.querySelectorAll("details.csteps")];
  cards.forEach((raw, i) => {
    const c = /** @type {HTMLDetailsElement & { _user?: boolean }} */ (raw);
    if (!c._user && (i < cards.length - 1 || c.classList.contains("alldone"))) c.open = false;
  });
}

/** @param {HTMLElement} el */
function syncMsgClass(el) {
  const hasProse = Boolean(el.querySelector(".cprose"));
  const hasSteps = Boolean(el.querySelector(".ctool, .cthink, .csteps"));
  el.classList.toggle("has-prose", hasProse);
  el.classList.toggle("only-steps", !hasProse && hasSteps);
}

/** @param {Block[]} blocks @returns {Block[]} */
function mergeConsecutiveThinks(blocks) {
  /** @type {Block[]} */
  const out = [];
  for (const b of blocks) {
    const prev = out[out.length - 1];
    if (b.kind === "think" && prev?.kind === "think") {
      const a = prev.text || "", c = b.text || "";
      out[out.length - 1] = { ...prev, text: a && c ? `${a}\n\n${c}` : (a || c) };
    } else out.push(b);
  }
  return out;
}

/** @param {HTMLElement} el @param {string} out */
function setToolOutput(el, out) {
  const cout = /** @type {ChatEl | null} */ (el.querySelector(".cout"));
  if (!cout) return;
  if (el instanceof HTMLDetailsElement && !el.open) {
    cout.dataset.raw = out;
    cout._lazyOut = out;
    return;
  }
  delete cout._lazyOut;
  setToolOut(cout, out);
}

/** @param {HTMLElement} raw */
function hydrateTool(raw) {
  const el = /** @type {ChatEl} */ (raw);
  const cout = /** @type {ChatEl | null} */ (el.querySelector(".cout"));
  if (el._lazyArgs !== undefined) {
    const args = el._lazyArgs;
    delete el._lazyArgs;
    const nodes = toolBody(args);
    if (cout) for (const node of nodes) el.insertBefore(node, cout);
    else el.append(...nodes);
  }
  if (cout && cout._lazyOut !== undefined) {
    const out = cout._lazyOut;
    delete cout._lazyOut;
    setToolOut(cout, out);
  }
}

/** @param {HTMLElement} el @param {HTMLElement} old */
function copyOldToolState(el, old) {
  el.className = old.className;
  if (el instanceof HTMLDetailsElement && old instanceof HTMLDetailsElement) el.open = old.open;
  const o = /** @type {ChatEl | null} */ (old.querySelector(".cout"));
  if (o) setToolOutput(el, o.dataset.raw ?? o.textContent ?? "");
  if (el instanceof HTMLDetailsElement && el.open) hydrateTool(el);
}

/** @param {ChatView} v @param {string} id @param {HTMLElement} el */
function restoreToolOutput(v, id, el) {
  if (!el.querySelector(".cout")) return;
  const old = v.tools.get(id);
  if (old) { copyOldToolState(el, old); return; }
  const done = v.outs?.get(id);
  if (!done) return;
  v.outs?.delete(id);
  setToolOutput(el, done.out || "(no output)");
  el.classList.toggle("err", Boolean(done.err));
}

/** @param {string} name @param {Record<string, unknown>} args */
function toolDetailsEl(name, args) {
  const desc = cmdOf(args) ? (pickStr(args, ["description", "toolSummary"])?.trim() || "") : "";
  const el = /** @type {ChatEl & HTMLDetailsElement} */ (h("details", { class: "ctool" },
    h("summary", {}, h("b", {}, name), " ",
      h("span", { class: desc ? "carg cmd" : "carg" }, toolArg(args)), desc ? h("span", { class: "cdesc" }, desc) : ""),
    h("pre", { class: "cout" })));
  el._lazyArgs = args;
  el.addEventListener("toggle", () => { if (el.open) hydrateTool(el); });
  return el;
}

/** @param {string} text */
function proseEl(text) {
  const el = h("div", { class: "cprose" });
  el.innerHTML = String(chatMarkdown(text));
  return el;
}

/** @param {ChatView} v @param {Extract<Block, { kind: "tool" }>} b */
function toolBlock(v, b) {
  const args = b.args || {}, sent = sentTo(args, hostOf(v.name));
  const sentBody = sent?.text ? proseEl(sent.text) : h("span", {}, "(message in the command)");
  const el = sent
    ? h("div", { class: "csent" }, peerLine("To", sent.to), sentBody, h("pre", { class: "cout" }))
    : toolDetailsEl(b.name, args);
  if (!sent && notesChange(args)) {
    el.classList.add("cnotes");
    /** @type {HTMLDetailsElement} */ (el).open = Boolean(S.prefs.notesopen);
    if (/** @type {HTMLDetailsElement} */ (el).open) hydrateTool(el);
  }
  restoreToolOutput(v, b.id, el);
  v.tools.set(b.id, el);
  return el;
}

/** @param {ChatView} v @param {Block} b */
function chatBlock(v, b) {
  switch (b.kind) {
    case "text": return proseEl(b.text);
    case "think": return thinkBlock(b.text);
    case "file": return chatFile(v, b);
    case "steps": return stepsWidget(Array.isArray(b.items) ? b.items : [], { open: true });
    case "tool": return toolBlock(v, b);
  }
}

/** @param {HTMLElement | null} card @param {string} [choice] @param {string} [how] */
function askDone(card, choice, how) {
  const row = card?.lastElementChild;
  if (!row?.querySelector("button, input.cother")) return;
  row.replaceWith(h("div", { class: "cdone" }, choice ? `→ ${choice.trim()}` : how || "Answered"));
}

/** @param {ChatView} v */
function clearChatFailure(v) {
  if (!v.failure) return;
  const btn = v.failure.querySelector("button");
  if (btn) { btn.disabled = true; btn.textContent = "Earlier error"; }
  v.failure = null;
}

/** @param {ChatView} v */
function syncChatFailure(v) {
  if (!v.failure) return;
  const retry = /** @type {(HTMLButtonElement & { requested?: boolean }) | null} */ (v.failure.querySelector("button"));
  const note = v.failure.querySelector("span");
  if (!retry || retry.requested) return;
  retry.disabled = Boolean(v.working);
  retry.textContent = v.working ? "Agent still working…" : "Try again";
  if (note) note.textContent = v.working ? "Stop the agent before trying again or choosing another model." : "Try again or choose another model below.";
}

/** @param {ChatView} v @param {string} text */
function chatFailure(v, text) {
  const retry = /** @type {HTMLButtonElement & { requested?: boolean }} */ (h("button", {
    type: "button", title: "Ask the agent to continue from where it stopped",
    onclick: () => {
      if (v.failure !== card || v.working || retry.disabled) return;
      if (v.socket?.readyState !== 1) { toast("Chat disconnected. Reconnecting…"); connectChat(v.name); return; }
      v.socket.send(JSON.stringify({ t: "say", d: "Please continue from where you stopped.", via: VIA }));
      retry.requested = true; retry.disabled = true; retry.textContent = "Retry requested…";
    },
  }, "Try again"));
  const card = h("div", { class: "cfailure", role: "alert" },
    h("strong", {}, "Agent request failed"), h("div", { class: "cfailuretext" }, text),
    h("div", { class: "cfailureacts" }, retry, h("span", {}, "Try again or choose another model below.")));
  if (v.failure?.isConnected) v.failure.replaceWith(card);
  else v.box.append(card);
  v.failure = card;
  syncChatFailure(v);
}

/** @param {ChatEl} blk */
function renderLiveProse(blk) {
  const reopenFolds = keepOpenFolds(blk);
  blk.innerHTML = String(chatMarkdown(blk._raw || "", { live: true }));
  reopenFolds();
}

/** Call before redrawing `el`; the returned function reopens the folds that were open.
 *  @param {HTMLElement} el */
function keepOpenFolds(el) {
  const open = new Set([...el.querySelectorAll("details.cfold[open] > summary")].map((s) => s.textContent || ""));
  return () => {
    if (!open.size) return;
    el.querySelectorAll("details.cfold").forEach((d) => {
      const key = d.querySelector("summary")?.textContent || "";
      if (key && open.has(key)) /** @type {HTMLDetailsElement} */ (d).open = true;
    });
  };
}

/** @param {ChatView} v @param {BtwItem} item */
function btwPrimaryAction(v, item) {
  if (item.status === "working") {
    return h("button", { type: "button", class: "btwact btwstop", onclick: () => { if (v.socket?.readyState === 1) v.socket.send(JSON.stringify({ t: "btw_abort", id: item.id })); } }, "Stop");
  }
  if (!item.text) return "";
  return h("button", { type: "button", class: "btwact", onclick: () => { void copyText(item.text).then(() => toast("Copied"), () => toast("Can't copy")); } }, "Copy");
}

/** @param {ChatView} v @param {BtwItem} item */
function btwActions(v, item) {
  const idx = v.btwIdx;
  const nav = v.btws.length > 1 ? [
    h("span", { class: "btwnav" },
      h("button", { type: "button", class: "btwnavbtn", disabled: idx <= 0 ? "" : null, "aria-label": "Previous side question",
        onclick: () => { v.btwIdx = Math.max(0, idx - 1); v.btws[v.btwIdx].dismissed = false; renderBtw(v); } }, "‹"),
      h("span", { class: "btwcount" }, `${idx + 1}/${v.btws.length}`),
      h("button", { type: "button", class: "btwnavbtn", disabled: idx >= v.btws.length - 1 ? "" : null, "aria-label": "Next side question",
        onclick: () => { v.btwIdx = Math.min(v.btws.length - 1, idx + 1); v.btws[v.btwIdx].dismissed = false; renderBtw(v); } }, "›")),
  ] : [];
  const close = h("button", { type: "button", class: "btwclose", "aria-label": "Dismiss side question", title: "Dismiss (Esc)", onclick: () => dismissBtw(v) }, "×");
  return h("span", { class: "btwacts" }, ...nav, btwPrimaryAction(v, item), close);
}

/** @param {BtwItem} item @param {boolean} working @param {boolean} isErr */
function btwBodyEl(item, working, isErr) {
  const body = h("div", { class: `btwbody${isErr ? " btwerr" : ""}` });
  if (item.text) {
    const prose = h("div", { class: `cprose${working ? " live" : ""}` });
    prose.innerHTML = String(chatMarkdown(item.text, { live: working }));
    body.append(prose);
  } else if (working) {
    body.append(h("div", { class: "btwwait" }, h("i", { class: "dot", "aria-hidden": "true" }), h("span", {}, "Answering side question…")));
  }
  return body;
}

/** @param {ChatView | null} v */
function renderBtw(v) {
  const el = v?.btwEl, item = v?.btws[v.btwIdx];
  if (!v || !el) return;
  if (!item || item.dismissed) { el.hidden = true; el.replaceChildren(); return; }
  const working = item.status === "working", isErr = item.status === "error";
  el.classList.toggle("working", working); el.classList.toggle("err", isErr);
  const head = h("div", { class: "btwhead" }, h("span", { class: "btwtag" }, "/btw"), h("span", { class: "btwq", title: item.q }, item.q), btwActions(v, item));
  const body = btwBodyEl(item, working, isErr);
  const prev = el.querySelector(".btwbody");
  const stick = !prev || prev.scrollHeight - prev.scrollTop - prev.clientHeight < 36;
  const savedTop = prev ? prev.scrollTop : 0;
  el.replaceChildren(head, body);
  el.hidden = false;
  body.scrollTop = stick ? body.scrollHeight : savedTop;
}

/** @param {ChatView | null} v */
function dismissBtw(v) {
  if (!v || v.btwIdx < 0 || v.btwIdx >= v.btws.length) return false;
  const item = v.btws[v.btwIdx];
  item.dismissed = true;
  v.btwIdx = -1;
  renderBtw(v);
  if (item.id && v.socket?.readyState === 1) v.socket.send(JSON.stringify({ t: "btw_dismiss", id: item.id }));
  return true;
}

/** @param {ChatView | null} v */
function reopenBtw(v) {
  if (!v?.btws.length) return false;
  v.btwIdx = v.btws.length - 1;
  v.btws[v.btwIdx].dismissed = false;
  renderBtw(v);
  return true;
}

const hasOpenBtw = () => ALL_PANES.some((p) => Boolean(p.view && p.view.btwIdx >= 0 && !p.view.btwEl.hidden));
function dismissOpenBtw() {
  if (sidePane.view && sidePane.view.btwIdx >= 0 && document.activeElement?.closest("#chat2pane")) return dismissBtw(sidePane.view);
  for (const p of ALL_PANES) if (p.view && p.view.btwIdx >= 0) return dismissBtw(p.view);
  return false;
}

/** @param {EventOf<"ask">} ev @param {(v: AnswerValue, shown: string) => void} answer @param {{ submit: HTMLButtonElement; sync: () => void } | null} multi */
function askOtherControls(ev, answer, multi) {
  const hasOpts = Array.isArray(ev.options) && ev.options.length > 0;
  if (!ev.other && hasOpts) return [];
  const own = h("input", {
    type: "text", class: "cother", placeholder: "Type something…", oninput: multi ? multi.sync : null,
    onkeydown: (/** @type {KeyboardEvent} */ e) => {
      if (e.key !== "Enter" || e.isComposing || !own.value.trim()) return;
      e.preventDefault();
      if (multi) multi.submit.click(); else answer({ other: own.value.trim() }, own.value);
    },
  });
  const sendOwn = !hasOpts ? h("button", { type: "button", class: "csubmit", onclick: () => { if (own.value.trim()) answer({ other: own.value.trim() }, own.value); } }, "Send") : null;
  return sendOwn ? [own, sendOwn] : [own];
}

/** @param {ChatView} v @param {EventOf<"ask">} ev */
function handleAsk(v, ev) {
  /** @param {AnswerValue} value @param {string} shown */
  const answer = (value, shown) => {
    if (sendConnected(v, { t: "answer", id: ev.id, value })) askDone(card, shown);
  };
  const title = h("div", { class: "cprose" });
  title.innerHTML = String(chatMarkdown(ev.title));
  /** @type {Set<string>} */
  const picked = new Set();
  const options = Array.isArray(ev.options) ? ev.options : [];
  const submit = ev.multi && options.length ? h("button", {
    type: "button", class: "csubmit", disabled: "",
    onclick: () => { const list = [...options.filter((o) => picked.has(o)), ...[typed()].filter(Boolean)]; answer(list, list.join(", ")); },
  }, "Submit") : null;
  const typed = () => /** @type {HTMLInputElement | null} */ (card.querySelector(".cother"))?.value.trim() || "";
  const sync = () => { if (submit) submit.disabled = !picked.size && !typed(); };
  const opts = options.map((o, i) => h("button", {
    type: "button", "aria-pressed": ev.multi ? "false" : null,
    onclick: (/** @type {MouseEvent} */ e) => {
      if (!ev.multi) { answer(o, o); return; }
      if (picked.has(o)) picked.delete(o); else picked.add(o);
      /** @type {HTMLElement} */ (e.currentTarget).setAttribute("aria-pressed", String(picked.has(o)));
      sync();
    },
  }, ev.hints?.[i] ? h("span", { class: "copt" }, h("b", {}, o), h("span", { class: "chint" }, ev.hints[i])) : o));
  const skip = ev.skip ? h("button", { type: "button", class: "cskip", onclick: () => answer(null, "Skipped") }, "Skip") : null;
  const stacked = Boolean(ev.hints?.length) || options.length > 4 || options.some((o) => String(o).length > 28);
  const card = h("div", { class: `cask${stacked ? " stack" : ""}`, "data-id": ev.id }, title, h("div", {}, ...opts, ...[submit, ...askOtherControls(ev, answer, submit && { submit, sync }), skip].filter(Boolean)));
  v.box.append(card);
}

/** @param {ChatView} v @param {string} text */
function editQueuedInPane(v, text) {
  if (v === sidePane.view) {
    const inp = chat2Box();
    if (inp) putInChat2Box(inp, [text, inp.value].filter(Boolean).join("\n"));
    return;
  }
  const msg = /** @type {HTMLTextAreaElement | null} */ ($("#msg"));
  editInBox([text, msg?.value || ""].filter(Boolean).join("\n"));
}

/** @param {string | undefined} s */
const flatText = (s) => String(s || "").replace(/\s+/g, " ").trim();

/** @param {Element[]} waiting */
function disableQueuedActions(waiting) {
  waiting.forEach((q) => q.querySelectorAll(".qacts button").forEach((b) => { /** @type {HTMLButtonElement} */ (b).disabled = true; }));
}

/** @param {EventOf<"queued">["keys"]} raw */
function queuedKeys(raw) {
  if (raw === true) return ["sendnow", "edit"];
  return Array.isArray(raw) ? raw : [];
}

/** @param {ChatView} v @param {EventOf<"queued">} ev @param {string[]} keys */
function queuedActions(v, ev, keys) {
  const waiting = () => [...v.box.querySelectorAll(".csending")].map((x) => /** @type {HTMLElement} */ (x));
  /** @param {string} label @param {() => void} then */
  const act = (label, then) => h("button", {
    type: "button", ...(label === "Send now" ? { class: "qnow", title: "Ctrl+Enter" } : {}),
    onclick: () => {
      if (v.socket?.readyState !== 1) { toast("Chat not connected yet"); return; }
      disableQueuedActions(waiting());
      then();
    },
  }, label);
  /** @type {HTMLElement[]} */
  const acts = [];
  if (keys.includes("sendnow")) acts.push(act("Send now", () => v.socket?.send(JSON.stringify({ t: "sendnow" }))));
  if (!ev.from && keys.includes("edit")) {
    acts.push(act("Edit", () => {
      const texts = waiting().map((q) => (q.dataset.from ? `[from ${q.dataset.from}] ` : "") + stripMentionNote(q.dataset.raw ?? q.firstChild?.textContent ?? ""));
      v.socket?.send(JSON.stringify({ t: "unhold" }));
      editQueuedInPane(v, texts.join("\n"));
    }));
  }
  if (!acts.length) { acts.push(h("span", { class: "qnote" }, "Sending…")); if (!ev.from && sendNowNext?.name === v.name) sendNowNext = null; }
  return acts;
}

/** @param {ChatView} v @param {string} qtxt */
function dropLocalSending(v, qtxt) {
  for (const q of v.box.querySelectorAll('.csending[data-local="1"]')) {
    if (flatText(stripMentionNote(/** @type {HTMLElement} */ (q).dataset.raw || "")) === qtxt) { q.remove(); return; }
  }
}

/** @param {EventOf<"queued">} ev @param {string} qSaid @param {string} qRest @param {HTMLElement[]} acts */
function queuedBubble(ev, qSaid, qRest, acts) {
  const from = ev.from || "";
  const body = from ? proseEl(qSaid) : h("span", {}, qSaid);
  const attrs = {
    class: `cmsg user cqueued csending${from ? " cpeer" : ""}`, "data-id": ev.id,
    "data-raw": ev.text, ...(from ? { "data-from": from } : {}),
  };
  return h("div", attrs, body, attachedFold(qRest), from ? peerLine("From", from) : "", h("div", { class: "qacts" }, ...acts));
}

/** @param {ChatView} v @param {EventOf<"queued">} ev */
function handleQueued(v, ev) {
  const keys = queuedKeys(ev.keys), acts = queuedActions(v, ev, keys);
  const stripped = stripMentionNote(ev.text), [qSaid, qRest] = splitAttached(stripped);
  if (!ev.from) dropLocalSending(v, flatText(stripped));
  v.box.append(queuedBubble(ev, qSaid, qRest, acts));
  const due = !ev.from && keys.includes("sendnow") && sendNowNext?.name === v.name && Date.now() - sendNowNext.at < 10e3;
  if (due && !chatBatch) { sendNowNext = null; sendWaitingNow(v); }
}

/** @param {ChatView} v @param {string} said @param {string} from */
function dropMatchingSending(v, said, from) {
  if (!from && v.pendingStart && said === flatText(stripMentionNote(v.pendingStart))) v.pendingStart = null;
  // A queued copy has already been acknowledged, even if a second local copy appears first.
  for (const raw of v.box.querySelectorAll(".csending[data-id]")) {
    const q = /** @type {HTMLElement} */ (raw);
    if ((q.dataset.from || "") !== from) continue;
    if (flatText(stripMentionNote(q.dataset.raw || "")) === said) { q.remove(); return; }
  }
  if (!from) dropLocalSending(v, said);
}

/** @param {ChatView} v @param {EventOf<"user">} ev */
function handleUser(v, ev) {
  clearChatFailure(v);
  const peerFrom = AGENT_FROM.test(ev.from || "") ? (ev.from || "") : "";
  dropMatchingSending(v, flatText(stripMentionNote(ev.text)), peerFrom);
  if (!peerFrom) {
    const clean = String(cleanHistoryText(ev.text) || "");
    if (clean && v.userHistory[v.userHistory.length - 1] !== clean) v.userHistory.push(clean);
  }
  v.box.append(userBubble(ev.text, ev.ts, peerFrom, ev.raw || ""));
  if (ev.raw) v.box.append(debugBlock("as the agent got it", ev.raw, true));
}

/** @param {ChatView} v @param {EventOf<"delta">} ev */
function handleDelta(v, ev) {
  const el = chatMsg(v, ev.m), key = `${ev.kind}${ev.i}`;
  let blk = /** @type {ChatEl | undefined} */ ([...el.children].find((c) => /** @type {HTMLElement} */ (c).dataset.k === key));
  if (!blk) {
    blk = /** @type {ChatEl} */ (h("div", { class: ev.kind === "text" ? "cprose live" : "cthink live", "data-k": key }));
    el.append(blk);
    syncMsgClass(el);
  }
  if (ev.kind === "text") {
    blk._raw = (blk._raw || "") + ev.d;
    if (liveDirty) liveDirty.add(blk);
    else renderLiveProse(blk);
  } else {
    blk.textContent = (blk.textContent || "") + ev.d;
  }
}

/** @param {ChatView} v @param {EventOf<"msg">} ev */
function handleMsg(v, ev) {
  const el = chatMsg(v, ev.m);
  if (!ev.blocks) return;
  const openThinks = new Set([...el.querySelectorAll("details.cthink")].map((d, i) => (/** @type {HTMLDetailsElement} */ (d).open ? i : -1)).filter((i) => i >= 0));
  const reopenFolds = keepOpenFolds(el);
  el.replaceChildren(...mergeConsecutiveThinks(ev.blocks).map((b) => chatBlock(v, b)));
  reopenFolds();
  if (openThinks.size) el.querySelectorAll("details.cthink").forEach((d, i) => { if (openThinks.has(i)) /** @type {HTMLDetailsElement} */ (d).open = true; });
  syncMsgClass(el);
  el.blocks = ev.blocks;
  if (!chatBatch) foldOldSteps(v.box);
}

/** @param {ChatView} v @param {EventOf<"status">} ev */
function handleStatus(v, ev) {
  v.lastStatus = ev;
  v.orchestrator = Boolean(ev.orchestrator);
  const info = classifyStatus(ev, v.name);
  for (const p of ALL_PANES) {
    const shown = p.id === "main" ? chatShown() : p.view;
    if (v === shown) p.renderStatus(ev);
    else if (!chatBatch && info.limitsUpdated && shown?.lastStatus && p.lastStatusInfo?.limitKey === info.limitKey) p.renderStatus(shown.lastStatus);
  }
}

/** @param {ChatView} v @param {EventOf<"btw">} ev */
function handleBtw(v, ev) {
  let idx = v.btws.findIndex((x) => x.id === ev.id);
  if (idx < 0) idx = v.btws.push({ id: ev.id, q: "", text: "", status: "working", dismissed: false }) - 1;
  const item = v.btws[idx];
  if (ev.q) item.q = ev.q;
  if (ev.status) item.status = ev.status;
  if (ev.text != null) item.text = ev.text;
  if (chatBatch) { if (!item.dismissed) v.btwIdx = idx; return; }
  item.dismissed = false; v.btwIdx = idx; renderBtw(v);
}

/** @param {ChatView} v @param {string} n @returns {HTMLElement | null} */
const turnActsOf = (v, n) => (v.turnActs?.dataset.acts === n ? v.turnActs : null) || v.box.querySelector(`.cturnacts[data-acts="${n}"]`);

/** @param {ChatView} v @param {number} ts */
function stampTurnEnd(v, ts) {
  const acts = turnActsOf(v, String(v.turn || 0));
  if (acts) (acts.querySelector(".cts") || acts.appendChild(h("span", { class: "cts" }))).textContent = stampTime(ts);
}

/** @param {ChatView} v @param {EventOf<"state">} ev */
function handleState(v, ev) {
  const stopped = v.working && ev.s !== "working";
  v.working = ev.s === "working";
  if (v.working) clearChatFailure(v); else syncChatFailure(v);
  v.status.hidden = !v.working;
  if (!chatBatch) {
    paneOfView(v)?.syncWorking();
    renderLiveSteps(v);
    if (stopped) void refreshGit();
  }
  if (!v.working && ev.ts) stampTurnEnd(v, ev.ts);
}
/** @type {{ [K in ChatEvent["t"]]: (v: ChatView, ev: EventOf<K>) => void }} */
const EVENT_HANDLERS = {
  clear(v) {
    v.box.replaceChildren();
    v.failure = null; v.working = false; v.steps = []; v.stepsExpanded = false; renderLiveSteps(v);
    v.btws = []; v.btwIdx = -1; renderBtw(v);
    v.userHistory = []; v.msgs.clear(); v.tools.clear(); v.outs?.clear(); v.turn = 0; v.turnBar = null; v.turnActs = null;
    deckContextBlock(v);
    if (v.pendingStart) showOptimisticSending(v, v.pendingStart);
  },
  btw: handleBtw,
  btw_delta(v, ev) {
    const idx = v.btws.findIndex((x) => x.id === ev.id);
    if (idx >= 0 && ev.d) { v.btws[idx].text += ev.d; if (!chatBatch && v.btwIdx === idx) renderBtw(v); }
  },
  btw_dismiss(v, ev) {
    const idx = v.btws.findIndex((x) => x.id === ev.id);
    if (idx < 0) return;
    v.btws[idx].dismissed = true;
    if (v.btwIdx === idx) { v.btwIdx = -1; if (!chatBatch) renderBtw(v); }
  },
  steps(v, ev) { v.steps = Array.isArray(ev.items) ? ev.items : []; if (!v.steps.length) v.stepsExpanded = false; renderLiveSteps(v); },
  hidden(v, ev) { v.box.append(debugBlock(ev.why, ev.text)); },
  user: handleUser,
  delta: handleDelta,
  msg: handleMsg,
  tool_end(v, ev) {
    const el = v.tools.get(ev.id);
    if (!el) { (v.outs ||= new Map()).set(ev.id, ev); return; }
    setToolOutput(el, ev.out || "(no output)");
    el.classList.toggle("err", Boolean(ev.err));
  },
  state: handleState,
  checkpoint() { if (!chatBatch) void refreshGit(); },
  menu(_v, ev) { fillMenu(ev); },
  status: handleStatus,
  note(v, ev) {
    if (ev.err) chatFailure(v, ev.text);
    else {
      v.box.append(h("div", { class: "cnote" }, ev.text));
      if (!chatBatch && /^Orchestrator split\b/.test(ev.text || "")) void loadPrefs();
    }
  },
  name() {},
  ask: handleAsk,
  answered(v, ev) { for (const c of v.box.querySelectorAll(`.cask[data-id="${CSS.escape(ev.id)}"]`)) askDone(/** @type {HTMLElement} */ (c), ev.choice || "", ev.how); },
  queued: handleQueued,
  unqueued(v, ev) { v.box.querySelector(`.cqueued[data-id="${CSS.escape(ev.id)}"]`)?.remove(); },
  sync() {},
};

/** @param {HTMLElement} el */
const turnPartHasContent = (el) => Boolean(el.textContent?.trim() || el.querySelector(".ctool")
  || [...el.querySelectorAll(".cprose.live")].some((b) => /** @type {ChatEl} */ (b)._raw?.trim()));

/** @param {HTMLElement} box @param {string} ns */
function turnHasContent(box, ns) {
  for (let el = /** @type {HTMLElement | null} */ (box.lastElementChild); el && !el.matches(".cturn, .cmsg.user:not(.cqueued)"); el = /** @type {HTMLElement | null} */ (el.previousElementSibling)) {
    if (el.dataset.turn === ns && turnPartHasContent(el)) return true;
  }
  return false;
}

/** @param {ChatView} v @param {number} n */
function finalizeTurnActs(v, n) {
  const box = v.box, ns = String(n);
  const acts = turnActsOf(v, ns);
  if (!acts) return;
  if (acts.hidden) acts.hidden = !turnHasContent(box, ns);
  if (acts !== box.lastElementChild) box.append(acts);
}

/** @param {ChatView} v @param {number} n */
function tagTurnParts(v, n) {
  const box = v.box, ns = String(n);
  const bar = (v.turnBar?.dataset.for === ns ? v.turnBar : null) || box.querySelector(`.cturn[data-for="${ns}"]`);
  const shut = Boolean(bar?.classList.contains("shut"));
  for (let el = /** @type {HTMLElement | null} */ (box.lastElementChild); el && !el.dataset.turn && !el.matches(".cturn, .cmsg.user:not(.cqueued)"); el = /** @type {HTMLElement | null} */ (el.previousElementSibling)) {
    if (el.matches(".cturnacts, .cqueued")) continue;
    el.dataset.turn = ns;
    el.classList.toggle("folded", shut);
  }
  if (!chatBatch) finalizeTurnActs(v, n);
}

const TURN_CONTENT_EVENTS = new Set(["delta", "msg", "note", "ask"]);

/** @param {ChatView} v @param {ChatEvent} ev */
function groupTurn(v, ev) {
  const box = v.box;
  if (ev.t === "user") {
    const n = v.turn = (v.turn || 0) + 1;
    const bar = h("button", { type: "button", class: "cturn", "data-for": String(n), onclick: () => foldTurn(n, v) });
    box.append(bar);
    const copy = (/** @type {string} */ kind, /** @type {string} */ label) => h("button", { type: "button", onclick: (/** @type {MouseEvent} */ e) => void copyTurn(n, kind, e.target, v) }, label);
    const save = (/** @type {string} */ kind, /** @type {string} */ label) => h("button", { type: "button", onclick: (/** @type {MouseEvent} */ e) => void saveTurn(n, kind, e.target, v) }, label);
    const acts = h("div", { class: "cturnacts", "data-acts": String(n), hidden: "" },
      h("button", { type: "button", class: "cturnhide", onclick: () => foldTurn(n, v) }, "Hide reply"),
      copy("turn", "Copy turn"), copy("nl", "Copy messages"),
      save("turn", "Save turn"), save("nl", "Save messages"));
    box.append(acts);
    v.turnBar = bar;
    v.turnActs = acts;
    if (!chatBatch) turnBar(n, v);
  }
  if (v.turn && TURN_CONTENT_EVENTS.has(ev.t)) { tagTurnParts(v, v.turn); if (!chatBatch) turnBar(v.turn, v); }
  if (!chatBatch) for (const q of box.querySelectorAll(".cqueued")) if (q !== box.lastElementChild) box.append(q);
}

/** @param {ChatView} v @param {ChatEvent} ev */
function chatEvent(v, ev) {
  if (chatBatch && ev.t === "user" && v.turn) finalizeTurnActs(v, v.turn);
  const fn = /** @type {(v: ChatView, ev: ChatEvent) => void} */ (EVENT_HANDLERS[ev.t]);
  if (fn) fn(v, ev);
  groupTurn(v, ev);
}

/** @param {number} ts */
function stampTime(ts) {
  const d = new Date(ts * 1000), t = d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  return d.toDateString() === new Date().toDateString() ? t : `${d.toLocaleDateString([], { month: "short", day: "numeric" })}, ${t}`;
}

/** @param {string} why @param {string} text @param {boolean} [open] */
function debugBlock(why, text, open = false) {
  return h("details", { class: "cdebug", ...(open ? { open: "" } : {}) }, h("summary", {}, `Deck debug · ${why}`), h("pre", {}, text));
}

/** @param {ChatView} v */
function deckContextBlock(v) {
  const block = debugBlock("Deck's instructions to the agent", "…");
  v.box.prepend(block);
  void api("GET", `${hostBase(hostOf(v.name))}/api/deck-context`)
    .then((res) => { const pre = block.querySelector("pre"); if (pre) pre.textContent = typeof res.text === "string" ? res.text : ""; })
    .catch(() => { const pre = block.querySelector("pre"); if (pre) pre.textContent = "(couldn't load them from this chat's host)"; });
}

const AGENT_FROM = /^(agent in .+|another agent)$/;
/** @param {string} dir @param {string} who */
function peerLine(dir, who) {
  const full = who.replace(/^agent in /, ""), s = full.includes("/") && S.sessions.find((x) => x.name === full);
  const name = s ? `${s.title || s.label}${hostOf(full) !== HOME_HOST ? ` · ${hostLabel(hostOf(full))}` : ""}` : full;
  return h("div", { class: "cfrom" }, `${dir} `, s ? h("button", { type: "button", class: "csess", title: full, onclick: (/** @type {MouseEvent} */ e) => { e.stopPropagation(); openSession(full); } }, name) : h("span", {}, name));
}

/** @param {string} t @param {number | undefined} ts */
function slashBubble(t, ts) {
  if (!/^\/[a-z][\w:-]*(\s[^\n]*)?$/i.test(t) && !/^\[Request interrupted by user/.test(t)) return null;
  const label = t.startsWith("[") ? "Interrupted" : t;
  return h("div", { class: "cmsg user cslash" }, h("span", {}, label), ts ? h("span", { class: "cts" }, `· ${stampTime(ts)}`) : "");
}

const SEND_RE = /(?:\/peer\/([^/\s'"]+))?\/api\/agent\/sessions\/([^/\s'"?]+)\/send/;
/** @param {string} s */
const safeDecode = (s) => { try { return decodeURIComponent(s); } catch { return s; } };

/** @param {Record<string, unknown>} args @param {string} host */
function sentTo(args, host) {
  const cmd = cmdOf(args);
  const m = cmd && cmd.match(SEND_RE);
  if (!m) return null;
  const c = cmd.replace(/'\\''/g, "'").replace(/'"(\$\{?\w+\}?)"'/g, "$1");
  let text = "";
  let t = c.match(/"text"\s*:\s*"((?:[^"\\]|\\.)*)"/);
  if (t) {
    const rawJson = `"${t[1].replace(/\r/g, "\\r").replace(/\n/g, "\\n").replace(/\t/g, "\\t")}"`;
    try { text = String(JSON.parse(rawJson)); } catch { text = t[1]; }
  }
  else if ((t = c.match(/\btext\s*=\s*(?:'((?:[^']|'')*)'|"([^"]*)")/))) text = t[1] !== undefined ? t[1].replace(/''/g, "'") : t[2];
  return { to: `${m[1] ? safeDecode(m[1]) : host}/${safeDecode(m[2])}`, text };
}

/** @param {string} text @param {number | undefined} ts @param {string} [from] @param {string} [raw] */
function userBubble(text, ts, from = "", raw = "") {
  const t = text.trim(), [said, rest] = splitAttached(stripMentionNote(text));
  const slash = !from ? slashBubble(t, ts) : null;
  if (slash) return slash;
  const back = h("button", {
    type: "button",
    onclick: (/** @type {MouseEvent} */ e) => {
      e.stopPropagation();
      const quote = `Let's go back to this:\n"${said}"\n`;
      if (sidePane.view?.box.contains(el)) {
        const inp = chat2Box();
        if (inp) putInChat2Box(inp, quote);
      } else editInBox(quote);
      el.classList.remove("open");
    },
  }, "↩ Back to this");
  const copy = h("button", {
    type: "button",
    onclick: (/** @type {MouseEvent} */ e) => {
      e.stopPropagation();
      void copyText(said || rest).then(
        () => { toast("Copied"); el.classList.remove("open"); },
        () => { toast("Can't copy"); },
      );
    },
  }, "Copy");
  const fold = h("button", {
    type: "button",
    onclick: (/** @type {MouseEvent} */ e) => { e.stopPropagation(); el.classList.remove("open"); el.classList.add("shut"); el.title = "Collapsed: tap to show it all"; },
  }, "Collapse");
  const body = from ? proseEl(said) : h("span", {}, said);
  const el = h("div", {
    class: `cmsg user${from ? " cpeer" : ""}`,
    "data-said": said,
    onclick: (/** @type {MouseEvent} */ e) => {
      if (!getSelection()?.isCollapsed) return;
      if (el.classList.contains("shut")) { el.classList.remove("shut"); el.removeAttribute("title"); return; }
      if (e?.target instanceof Element && e.target.closest("a, button, summary")) return;
      if (!el.classList.contains("open")) fold.hidden = !foldable(body);
      el.classList.toggle("open");
    },
  }, body, attachedFold(rest), concatFold(raw), from ? peerLine("From", from) : "", ts ? h("div", { class: "cts" }, stampTime(ts)) : "", h("div", { class: "uacts" }, fold, copy, back));
  return el;
}

/** @param {HTMLElement} body */
function foldable(body) {
  const s = getComputedStyle(body), line = parseFloat(s.lineHeight) || parseFloat(s.fontSize) * 1.5;
  return body.getBoundingClientRect().height / uiZoom() > 2.5 * line || Boolean(body.parentElement?.querySelector(".cattached"));
}

const DECK_MENTION_NOTE = /\n\n\[Deck: (?:mentioned sessions|tagged workflows): [^\n]+\](?:\n\[Deck: (?:mentioned sessions|tagged workflows): [^\n]+\])*$/;
/** @param {string} s */
const stripMentionNote = (s) => s.replace(DECK_MENTION_NOTE, "");
const ATTACHED = "\n\n---\nAttached:\n\n", ATTACHED_HEAD = "---\nAttached:\n\n";

/** @param {string} text @returns {[string, string]} */
function splitAttached(text) {
  if (text.startsWith(ATTACHED_HEAD)) return ["", text.slice(ATTACHED_HEAD.length).trim()];
  const cut = text.indexOf(ATTACHED);
  return cut < 0 ? [text, ""] : [text.slice(0, cut), text.slice(cut + ATTACHED.length).trim()];
}

/** @param {string} rest */
function attachedFold(rest) {
  if (!rest) return "";
  const titles = [...rest.matchAll(/^## \d+\. (.+)$/gm)].map((m) => m[1]);
  const body = h("div", { class: "cprose" });
  body.innerHTML = String(chatMarkdown(rest));
  return h("details", { class: "cattached", onclick: (/** @type {MouseEvent} */ e) => e.stopPropagation() },
    h("summary", {}, `Attached (${titles.length || 1}): ${titles.join(", ") || "shelf items"}`), body);
}

const DECK_ATTACHED_NOTE = /\[Deck: attached note([^\]]*)\]\n([\s\S]*?)\n\[\/Deck: attached note\]/g;
/** @param {string} raw @returns {{ label: string; text: string }[]} */
function parseConcatNotes(raw) {
  if (!raw) return [];
  const out = [];
  for (const m of raw.matchAll(DECK_ATTACHED_NOTE)) {
    const meta = (m[1] || "").trim()
      .replace(/^\(auto-concatenated by Deck, separate from user message\)\s*/i, "")
      .replace(/^from\s+/i, "");
    out.push({ label: meta || "background note", text: (m[2] || "").trim() });
  }
  return out;
}

/** @param {string} raw */
function concatFold(raw) {
  const notes = parseConcatNotes(raw);
  if (!notes.length) return "";
  const who = notes.map((n) => n.label).join(", ");
  const text = notes.map((n) => (notes.length > 1 ? `[${n.label}]\n${n.text}` : n.text)).join("\n\n");
  const body = h("pre", { class: "cconcat-body" }, text);
  return h("details", { class: "cattached cconcat", onclick: (/** @type {MouseEvent} */ e) => e.stopPropagation() },
    h("summary", {}, `Concatenated by Deck (${notes.length}): ${who}`), body);
}

/** @param {number} n @param {ChatView | null} [v] */
function foldTurn(n, v = S.chatView) {
  if (!v) return;
  const box = v.box, bar = /** @type {HTMLElement | null} */ (box.querySelector(`.cturn[data-for="${n}"]`));
  if (!bar) return;
  const shut = !bar.classList.contains("shut");
  bar.classList.toggle("shut", shut);
  for (const el of box.querySelectorAll(`:scope > [data-turn="${n}"], .cturnacts[data-acts="${n}"]`)) el.classList.toggle("folded", shut);
  turnBar(n, v);
  if (shut && bar.getBoundingClientRect().top < box.getBoundingClientRect().top) bar.scrollIntoView({ block: "start" });
}

/** @type {{ name: string; at: number } | null} */
let sendNowNext = null;
/** @param {ChatView | null} [v] */
function sendWaitingNow(v = S.chatView) {
  if (!v || v.socket?.readyState !== 1) return false;
  const waiting = [...v.box.querySelectorAll(".csending")];
  if (!waiting.some((q) => q.querySelector(".qnow:not([disabled])"))) return false;
  disableQueuedActions(waiting);
  v.socket.send(JSON.stringify({ t: "sendnow" }));
  return true;
}

/** @param {number} n @param {ChatView | null} [v] */
function turnBar(n, v = S.chatView) {
  if (!v) return;
  const bar = /** @type {HTMLElement | null} */ (v.box.querySelector(`.cturn[data-for="${n}"]`));
  if (bar) setBars([measureBar(bar, undefined, undefined, v)]);
}

/** @param {ChatView} v @param {boolean} force */
function refreshViewBars(v, force) {
  if (!v.box.isConnected || v.box.classList.contains("parked")) return;
  const font = parseFloat(getComputedStyle(v.box).fontSize), key = `${v.box.clientWidth}/${font}`;
  if (!force && v.barsKey === key) return;
  v.barsKey = key;
  /** @type {Map<string, Element[]>} */
  const parts = new Map();
  for (const el of v.box.children) {
    const t = /** @type {HTMLElement} */ (el).dataset.turn;
    if (t) (parts.get(t) || parts.set(t, []).get(t))?.push(el);
  }
  setBars([...v.box.querySelectorAll(":scope > .cturn")].map((bar) => measureBar(/** @type {HTMLElement} */ (bar), parts.get(/** @type {HTMLElement} */ (bar).dataset.for || "") || [], font, v)));
}

/** @param {boolean} [force] @param {ChatView | null} [target] */
function refreshBars(force = true, target = null) {
  const list = target ? [target] : ALL_PANES.map((p) => p.view).filter((x) => x !== null);
  for (const v of list) refreshViewBars(v, force);
}

/** @param {HTMLElement} bar @param {Element[] | NodeListOf<Element> | undefined} els @param {number | undefined} font @param {ChatView | null} [v] */
function measureBar(bar, els, font, v = S.chatView) {
  const box = v?.box;
  if (!box) return { bar, parts: 0, long: false };
  const list = [...(els ?? box.querySelectorAll(`:scope > [data-turn="${bar.dataset.for || ""}"]`))];
  const f = font ?? parseFloat(getComputedStyle(box).fontSize);
  let long = true;
  if (list.length && !bar.classList.contains("shut")) {
    const drawn = list.map((el) => el.getBoundingClientRect()).filter((r) => r.height);
    const height = drawn.length ? (Math.max(...drawn.map((r) => r.bottom)) - Math.min(...drawn.map((r) => r.top))) / uiZoom() : 0;
    long = height >= 12 * 1.45 * f;
  }
  return { bar, parts: list.length, long };
}

/** @param {{ bar: HTMLElement; parts: number; long: boolean }[]} list */
function setBars(list) {
  for (const { bar, parts, long } of list) {
    bar.hidden = !parts || !long;
    bar.textContent = bar.classList.contains("shut") ? `Reply hidden · ${parts} part${parts === 1 ? "" : "s"}` : "Hide reply";
  }
}

function saveChat2State() {
  try { if (sidePane.name && !isDraft(sidePane.name)) localStorage.setItem(CHAT2_SESS_KEY, sidePane.name); } catch { return; }
}

function chat2Candidates() {
  return S.sessions.filter((s) => s.chat && !s.offline && (s.running || s.draft || s.name === S.attached || s.name === sidePane.name))
    .sort((a, b) => (a.host === HOME_HOST ? 0 : 1) - (b.host === HOME_HOST ? 0 : 1) || (b.created || 0) - (a.created || 0));
}

const chat2Box = () => /** @type {HTMLTextAreaElement | null} */ ($("#chat2msg"));
function syncChat2HasText() {
  $("#chat2say")?.classList.toggle("has-text", Boolean(chat2Box()?.value.trim() || attachItemsOf(sidePane.name).length));
}
/** @param {HTMLTextAreaElement} inp @param {string} text */
function putInChat2Box(inp, text) {
  resetHistoryNav("chat2");
  inp.value = text; fitMsg(inp); syncChat2HasText(); inp.focus();
}

/** @param {boolean} isEmpty */
function setChat2EmptyState(isEmpty) {
  const empty = $("#chat2empty"), say = $("#chat2say");
  if (empty) empty.hidden = !isEmpty;
  if (say) say.hidden = isEmpty;
}

function detachChat2() {
  if (!sidePane.view) return;
  closeChat2Palette();
  stopChat2Dictation();
  useChat2Draft(null);
  if (S.menuReq && S.menuReq.pop === $("#chat2msgmenu")) closeMenu();
  sidePane.parkView();
  sidePane.lastStatusInfo = null;
  sidePane.syncToLatest();
  sidePane.syncWorking();
  sidePane.renderStatus(null);
  renderChat2Attached();
}

/** @param {string} name @param {HTMLElement} stack */
function mountSideView(name, stack) {
  const body = $("#chat2body");
  detachChat2();
  const v = chatViewFor(name);
  sidePane.view = v;
  sidePane.name = name;
  v.box.classList.remove("parked");
  stack.replaceChildren(v.box, sidePane.latestBtn);
  if (body && v.stepsEl.parentNode !== body) body.append(v.stepsEl);
  if (body && v.btwEl.parentNode !== body) body.append(v.btwEl);
  renderLiveSteps(v); renderBtw(v); sidePane.syncWorking();
  renderChat2Attached(); useChat2Draft(name); syncChat2HasText();
  sidePane.renderStatus(v.lastStatus || null);
  setChat2EmptyState(false);
  const msg = $("#chat2msg"); if (msg) fitMsg(msg);
  refreshBars(true, v); sidePane.restoreScroll(v);
}

/** @param {string} name */
function attachChat2(name) {
  const pane = $("#chat2pane"), stack = $("#chat2stack");
  if (!pane || !stack) return;
  if (!name || !S.sessions.some((s) => s.name === name && s.chat)) {
    detachChat2(); sidePane.name = ""; setChat2EmptyState(true); syncChat2Picker(); saveChat2State();
    return;
  }
  if (name === S.attached) { swapChats(); return; }
  if (sidePane.view?.name !== name) mountSideView(name, stack);
  connectChat(name);
  syncChat2Picker();
  saveChat2State();
}

function syncChat2Chips() {
  for (const raw of document.querySelectorAll("#chips .chip[data-name]")) {
    const el = /** @type {HTMLElement} */ (raw), n = el.dataset.name;
    const isRight = S.pane.k === "chat2" && Boolean(sidePane.name) && n === sidePane.name;
    const isLeft = S.pane.k === "chat2" && Boolean(S.attached) && n === S.attached;
    el.classList.toggle("on2", isRight);
    if (isLeft) el.dataset.pane = "L";
    else if (isRight) el.dataset.pane = "R";
    else delete el.dataset.pane;
  }
}

/** @param {Session} cur */
function sessionIconNode(cur) {
  if (cur.type === "terminal") return "$";
  return cur.computer ? ICON.computer : icon(cur.type);
}

/** @param {Session | null | undefined} cur @param {Session[]} list @param {boolean} multiHost */
function chat2HeaderTitle(cur, list, multiHost) {
  if (cur) return `${cur.title || cur.label}${multiHost ? ` · ${hostLabel(cur.host)}` : ""}`;
  return list.length ? "Pick a chat" : "No other chats";
}

/** @param {Session | null | undefined} cur @param {Session[]} list */
function paintChat2Header(cur, list) {
  const multiHost = new Set(list.map((s) => s.host)).size > 1;
  const titleEl = $("#chat2title"), iconEl = $("#chat2icon"), swapBtn = /** @type {HTMLButtonElement | null} */ ($("#chat2swap"));
  if (titleEl) titleEl.textContent = chat2HeaderTitle(cur, list, multiHost);
  if (iconEl) {
    iconEl.className = `chat2icon${cur?.type ? ` t-${cur.type}` : ""}`;
    if (cur) iconEl.replaceChildren(sessionIconNode(cur));
    else iconEl.replaceChildren();
  }
  if (swapBtn) swapBtn.disabled = !sidePane.name || !S.attached || sidePane.name === S.attached;
}

function syncChat2Picker() {
  const list = chat2Candidates();
  if (S.pane.k === "chat2" && (!sidePane.name || !list.some((s) => s.name === sidePane.name))) {
    const next = list.find((s) => s.name !== S.attached);
    if (next) { attachChat2(next.name); return; }
    detachChat2(); sidePane.name = ""; setChat2EmptyState(true);
  }
  const cur = sidePane.name ? list.find((s) => s.name === sidePane.name) : null;
  paintChat2Header(cur, list);
  syncChat2Chips();
}

/** @param {string} [pickName] */
function enterChat2(pickName = "") {
  const pane = $("#chat2pane");
  if (pane) pane.hidden = false;
  let saved = "";
  try { saved = localStorage.getItem(CHAT2_SESS_KEY) || ""; } catch { saved = ""; }
  const cands = chat2Candidates();
  const target = [pickName, sidePane.name, saved].find((n) => n && n !== S.attached && cands.some((s) => s.name === n))
    || cands.find((s) => s.name !== S.attached)?.name || "";
  attachChat2(target);
  refreshBars(false);
}

function leaveChat2() {
  const pane = $("#chat2pane");
  if (pane) pane.hidden = true;
  detachChat2();
  syncChat2Picker();
  saveChat2State();
  refreshBars(false);
}

/** @param {boolean} on @param {string} [pickName] @param {{ suspend?: boolean }} [opts] */
function setChat2(on, pickName = "", { suspend = false } = {}) {
  if (on) { setPane({ k: "chat2" }, { pickName }); return; }
  if (!suspend) S.chat2Wanted = false;
  if (S.pane.k === "chat2") setPane({ k: "none" });
}

/** @param {string} name */
function openChat2(name) {
  if (!wide.matches) { openSession(name); return; }
  if (name === S.attached) { if (S.pane.k === "chat2" && sidePane.name) swapChats(); else setChat2(true); return; }
  setChat2(true, name);
}

function swapChats() {
  if (S.pane.k !== "chat2" || !sidePane.name || !S.attached || sidePane.name === S.attached) return;
  const left = S.attached, right = sidePane.name;
  swappingChats = true;
  try { detachChat2(); sidePane.name = ""; openSession(right); }
  finally { swappingChats = false; }
  if (S.sessions.some((s) => s.name === left && s.chat)) attachChat2(left);
}

$("#chat2head")?.addEventListener("click", () => setChat2(true));
$("#chat2close")?.addEventListener("click", () => setChat2(false));
$("#chat2swap")?.addEventListener("click", () => swapChats());
/** The host a new right-pane chat opens on: the left chat's, else the right chat's, else this Deck's. */
function chat2NewHost() {
  const near = [S.attached, sidePane.name].find((n) => n && S.sessions.some((s) => s.name === n && !s.offline));
  return near ? hostOf(near) : HOME_HOST;
}
/** @param {boolean} [pick] */
const newChat2 = (pick = false) => void openNew(chat2NewHost(), pick, { pane: "chat2" });
$("#chat2new")?.addEventListener("click", () => newChat2());
$("#chat2new")?.addEventListener("contextmenu", (e) => { e.preventDefault(); newChat2(true); });
/** @param {Session} s @param {boolean} multiHost */
function chat2RowNote(s, multiHost) {
  const where = s.name === S.attached ? "left pane" : "";
  return [where, multiHost ? hostLabel(s.host) : ""].filter(Boolean).join(" · ");
}
/** @param {HTMLButtonElement} btn @param {Session} s @param {boolean} multiHost */
function fillChat2Row(btn, s, multiHost) {
  const title = s.title || s.label, note = chat2RowNote(s, multiHost), working = s.state === "working";
  btn.classList.add("c2row");
  btn.classList.toggle("on", s.name === sidePane.name);
  if (s.name === sidePane.name) btn.setAttribute("aria-current", "true");
  btn.title = title;
  btn.dataset.find = `${title} ${hostLabel(s.host)} ${AGENT_NAME[s.type] || s.type}`.toLowerCase();
  btn.replaceChildren(
    h("span", { class: `chat2icon t-${s.type}`, "aria-hidden": "true" }, sessionIconNode(s)),
    h("span", { class: "c2title" }, title),
    ...(working ? [h("span", { class: "c2busy", title: "Working", role: "img", "aria-label": "Working" })] : []),
    ...(note ? [h("span", { class: "c2note" }, note)] : []),
  );
  return btn;
}
/** @param {HTMLElement} menu @param {string} text */
function filterChat2Menu(menu, text) {
  const words = text.toLowerCase().split(/\s+/).filter(Boolean);
  let shown = 0;
  for (const row of /** @type {NodeListOf<HTMLElement>} */ (menu.querySelectorAll(".c2row"))) {
    row.hidden = !words.every((w) => (row.dataset.find || "").includes(w));
    if (!row.hidden) shown++;
  }
  const none = /** @type {HTMLElement | null} */ (menu.querySelector(".c2none"));
  if (none) none.hidden = shown > 0;
}
/** @param {HTMLElement} menu @param {KeyboardEvent} e */
function chat2MenuKey(menu, e) {
  if (e.isComposing) return;
  const rows = /** @type {HTMLElement[]} */ ([...menu.querySelectorAll(".c2row:not([hidden])")]);
  const input = menu.querySelector("input"), at = rows.indexOf(/** @type {HTMLElement} */ (document.activeElement));
  if (e.key === "Enter" && e.target === input) { e.preventDefault(); rows[0]?.click(); return; }
  const step = { ArrowDown: 1, ArrowUp: -1 }[e.key];
  if (!step) return;
  e.preventDefault();
  const next = at + step;
  if (next < 0) input?.focus(); else rows[Math.min(next, rows.length - 1)]?.focus();
}

$("#chat2titlebtn")?.addEventListener("click", (e) => {
  const btn = /** @type {HTMLElement} */ (e.currentTarget), r = btn.getBoundingClientRect();
  const list = chat2Candidates().sort((a, b) => (b.activity || 0) - (a.activity || 0));
  const host = chat2NewHost(), multiHost = new Set([...list.map((s) => s.host), host]).size > 1;
  const find = h("input", { type: "search", placeholder: "Find a chat", autocomplete: "off", "aria-label": "Find a chat" });
  const menu = popMenu(r.left, r.bottom + 4, (item) => {
    const fresh = item("", () => newChat2());
    fresh.classList.add("c2new");
    fresh.replaceChildren(h("span", { class: "c2title" }, "+ New chat"), ...(multiHost ? [h("span", { class: "c2note" }, `on ${hostLabel(host)}`)] : []));
    return [
      h("div", { class: "c2top" }, fresh, find),
      ...list.map((s) => fillChat2Row(item("", () => { if (s.name === S.attached) swapChats(); else attachChat2(s.name); }), s, multiHost)),
      h("div", { class: "c2none", hidden: list.length > 0 }, "No matching chats"),
    ];
  }, btn);
  if (!menu) return;
  menu.classList.add("chat2menu");
  find.addEventListener("input", () => filterChat2Menu(menu, find.value));
  menu.addEventListener("keydown", (ev) => chat2MenuKey(menu, ev));
  find.focus();
});
$("#chat2stop")?.addEventListener("click", () => { sendConnected(sidePane.view, { t: "abort" }); });
$("#chat2msg")?.addEventListener("input", (e) => { fitMsg(/** @type {HTMLElement} */ (e.target)); syncChat2HasText(); updatePalette("chat2"); });
/** @param {KeyboardEvent} e */
function submitChat2Enter(e) {
  e.preventDefault();
  const sendNow = e.ctrlKey || e.metaKey, inp = /** @type {HTMLTextAreaElement} */ (e.target);
  if (sendNow && !inp.value.trim() && sendWaitingNow(sidePane.view)) return;
  const form = /** @type {(HTMLFormElement & { _sendNow?: boolean }) | null} */ ($("#chat2say"));
  if (form) { form._sendNow = sendNow; form.requestSubmit(); }
}

/** @param {KeyboardEvent} e */
function onChat2Keydown(e) {
  if (handlePaletteKey("chat2", e) || handleHistoryKey("chat2", e)) return;
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) submitChat2Enter(e);
}
$("#chat2msg")?.addEventListener("keydown", onChat2Keydown);

/** @param {ChatView} v @param {HTMLTextAreaElement} inp */
function clearChat2Box(v, inp) {
  resetHistoryNav("chat2");
  inp.value = ""; keepChat2Draft(); sessionAttaches.delete(v.name);
  renderChat2Attached(); fitMsg(inp); syncChat2HasText(); inp.focus();
}

/** @param {{ v: ChatView; inp: HTMLTextAreaElement; rawVal: string; typed: string; now: boolean }} ctx */
function submitChat2Draft({ v, inp, rawVal, typed, now }) {
  const d = getDraft(v.name), text = String(withMentions(typed, v.name));
  const restore = () => { if (sidePane.view !== v || inp.value) return; inp.value = rawVal; fitMsg(inp); syncChat2HasText(); };
  recordSentMessage(v.name, rawVal);
  clearChat2Box(v, inp);
  if (d?.committing || typed.startsWith("/")) {
    /** @type {OutMsg} */
    const payload = { t: "say", d: text, via: VIA, ...(now ? { now: true } : {}) };
    if (!queueChatPayload(v, payload)) { toast("Chat not connected yet"); return; }
    setOptimisticWorking(v, true);
    if (!d?.committing) {
      void Promise.resolve(materializeDraft(v.name, { text: "" })).then((real) => {
        if (real) return;
        const i = v.outbox.indexOf(payload);
        if (i >= 0) v.outbox.splice(i, 1);
        setOptimisticWorking(v, false); restore();
      });
    }
    return;
  }
  void Promise.resolve(materializeDraft(v.name, { text })).then((real) => { if (!real) restore(); });
}

/** @param {ChatView} v @param {HTMLTextAreaElement} inp @param {string} rawVal @param {string} typed */
function submitChat2Btw(v, inp, rawVal, typed) {
  const btwMatch = /^\/btw(?:\s+([\s\S]*))?$/i.exec(typed);
  if (!btwMatch) return false;
  if (!(btwMatch[1] || "").trim()) { clearChat2Box(v, inp); if (!reopenBtw(v)) toast("Usage: /btw <question>"); return true; }
  if (S.sessions.find((x) => x.name === v.name)?.offline) { toast("That host is offline"); return true; }
  if (isDraft(v.name)) { toast("Send a first message before using /btw"); return true; }
  if (!queueChatPayload(v, { t: "say", d: typed, via: VIA })) { toast("Chat not connected yet"); return true; }
  recordSentMessage(v.name, rawVal); clearChat2Box(v, inp);
  return true;
}

/** @param {ChatView} v @param {string} text @param {boolean} now */
function sendLiveChat2(v, text, now) {
  if (now && v.working) sendNowNext = { name: v.name, at: Date.now() };
  /** @type {OutMsg} */
  const payload = { t: "say", d: text, via: VIA, ...(now ? { now: true } : {}) };
  return queueChatPayload(v, payload);
}

/** @param {ChatView} v @param {HTMLTextAreaElement} inp @param {boolean} forceNow */
function submitChat2(v, inp, forceNow) {
  if (attachItemsOf(v.name).some((a) => a.fixed)) { toast("Wait for files to finish uploading"); return; }
  const rawVal = inp.value, typed = String(withAttachedFor(v.name, rawVal)).trim();
  if (!typed || submitChat2Btw(v, inp, rawVal, typed)) return;
  if (S.sessions.find((x) => x.name === v.name)?.offline) { toast("That host is offline"); return; }
  const modeNow = S.prefs.sendmode === "now", now = forceNow ? !modeNow : modeNow;
  if (isDraft(v.name)) { submitChat2Draft({ v, inp, rawVal, typed, now }); return; }
  if (!sendLiveChat2(v, String(withMentions(typed, v.name)), now)) { toast("Chat not connected yet"); return; }
  recordSentMessage(v.name, rawVal);
  if (!typed.startsWith("/")) setOptimisticWorking(v, true);
  clearChat2Box(v, inp);
}

$("#chat2say")?.addEventListener("submit", (e) => {
  e.preventDefault();
  closeChat2Palette(); stopChat2Dictation(true);
  if (S.menuReq?.pop === $("#chat2msgmenu")) closeMenu();
  const form = /** @type {HTMLFormElement & { _sendNow?: boolean }} */ (e.currentTarget);
  const inp = chat2Box(), v = sidePane.view;
  const forceNow = Boolean(form._sendNow); form._sendNow = false;
  if (!v || !inp) return;
  if (runCustomCommand(inp.value)) clearChat2Box(v, inp);
  else submitChat2(v, inp, forceNow);
});

/** @param {boolean} v */
const setChatShell = (v) => { chatShell = v; };
/** @param {{ name: string; at: number } | null} v */
const setSendNowNext = (v) => { sendNowNext = v; };

export {
  ATTACHED, STATUS_DEFAULTS, ChatPane, mainPane, sidePane, attachChat, chatCache, chatShell, chatShown, connectChat,
  dismissOpenBtw, enterChat2, evictChat, hasOpenBtw, leaveChat2, migrateDraftChat, noteChats, openChat2, parkChat,
  parseContextPct, pruneChatCopies, queueChatPayload, refreshBars, refreshStatusBar, renderDraftStatus, reopenBtw,
  sendConnected, sendWaitingNow, setChatShell, setOptimisticWorking, setSendNowNext, showOptimisticSending,
  splitAttached, statusInfo, stripMentionNote, swapChats, syncChat2HasText, syncChat2Picker, thinkBlock, toolArg, syncBrainButtons,
};
