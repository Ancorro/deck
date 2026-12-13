// ---- the message box and its tools: slash keys and menus, Harness, Move host, Send, dictation,
// drafts, and the shelf items attached to the next message ----
import {
  $, AGENTS, AGENT_NAME, AGENT_TYPES, HOME_HOST, api, attached, chatView, clearSessionPatch, codeOn, copyText,
  getDraft, h, hostBase, hostOf, hostRow, isDraft, menuReq, menuSession, patchSession, poll, prefs, realName,
  renderList, reviewOn, sessions, setMenuReq, setMenuSession, toast, uiZoom, upsertSession, view, wide, ws,
} from "./01-core.js";
import { loadTabTrash, materializeDraft } from "./05-tabs.js";
import { VIA, say } from "./06-terminal.js";
import {
  chat2Name, chat2View, chatShell, dismissOpenBtw, hasOpenBtw, parseContextPct, queueChatPayload, renderChat2Status,
  renderDraftStatus, renderStatusBar, reopenBtw, sendWaitingNow, setOptimisticWorking, setSendNowNext, statusInfo,
  syncChat2HasText,
} from "./07-chat.js";
import { chatMarkdown } from "./08-markdown.js";
import { fullItem, loadShelf, shelfLive } from "./10-shelf.js";
import { codeShown, codeTabs } from "./12-code.js";
import { hostLabel, hostList, loadHosts, saveSetting } from "./13-settings.js";

function paneCtx(isChat2 = false) {
  return isChat2
    ? { isChat2: true, name: chat2Name, view: chat2View, pop: $("#chat2msgmenu"), msgbar: $("#chat2say .msgbar"),
      bar: $("#chat2bar"), box: $("#chat2msg"), slashPop: $("#chat2slashmenu"), upfile: $("#chat2upfile") }
    : { isChat2: false, name: attached, view: chatView, pop: $("#msgmenu"), msgbar: $("#msgbar"),
      bar: $("#agentbar"), box: $("#msg"), slashPop: $("#slashmenu"), upfile: $("#upfile") };
}
const ctxFromBtn = (btn) => paneCtx(Boolean(btn?.closest?.("#chat2say")));

function sendToCtx(ctx, text) {
  if (!ctx?.isChat2) {
    if (chatView && isDraft(attached)) return sendDraftCommand(attached, text);
    return say(text);
  }
  const target = ctx.name, v = ctx.view;
  if (!target || !v) return false;
  if (isDraft(target)) return sendDraftCommand(target, text, { view: v });
  return queueChatPayload(v, { t: "say", d: text, via: VIA });
}

function sendDraftCommand(target, text, { sendNow = false, onFail = null, view: targetView = null } = {}) {
  const v = targetView || chatView;
  if (!v || v.name !== target) return false;
  const payload = { t: "say", d: text, via: VIA, now: sendNow };
  if (!queueChatPayload(v, payload)) return false;
  const d = getDraft(target);
  if (!d?.committing) {
    materializeDraft(target, { text: "" }).then((real) => {
      if (!real) {
        const i = v.outbox?.indexOf(payload) ?? -1;
        if (i >= 0) v.outbox.splice(i, 1);
        onFail?.();
      }
    });
  }
  return true;
}

for (const k of document.querySelectorAll("#harness button[data-cmd], .msgbar button[data-cmd]")) k.onclick = () => {
  showHarness(false);
  const inChat2 = Boolean(k.closest("#chat2say"));
  if (inChat2) {
    const ctx = paneCtx(true);
    if (menuReq?.btn === k) { closeMenu(); return; }
    if (k.dataset.cmd === "/model") { openModelPicker(k, ctx); return; }
    openMenu(k);
    return;
  }
  if (k.closest(".msgbar") && chatShell) {
    if (menuReq?.btn === k) { closeMenu(); return; }
    if (k.dataset.cmd === "/model") { openModelPicker(k); return; }
    openMenu(k);
    return;
  }
  if (chatView && isDraft(attached)) {
    if (!sendDraftCommand(attached, k.dataset.cmd)) toast("Chat not connected yet");
    return;
  }
  if (!say(k.dataset.cmd)) toast("Terminal not connected yet");
};
const providerCache = new Map();
const providerInflight = new Map();
const MODELS_CACHE_KEY = "deck-models-cache";
const MODELS_CLIENT_TTL = 30 * 60e3;
function readStoredModels() {
  try {
    const raw = JSON.parse(localStorage.getItem(MODELS_CACHE_KEY) || "{}");
    return raw && typeof raw === "object" ? raw : {};
  } catch { return {}; }
}
function getCachedProviders(at) {
  let hit = providerCache.get(at);
  if (hit) return hit;
  const stored = readStoredModels()[at];
  if (stored && Array.isArray(stored.providers) && stored.providers.length) {
    hit = { at: Number(stored.at) || 0, providers: stored.providers };
    providerCache.set(at, hit);
    return hit;
  }
  return null;
}
function saveCachedProviders(at, providers) {
  const entry = { at: Date.now(), providers };
  providerCache.set(at, entry);
  try {
    const all = readStoredModels();
    all[at] = entry;
    localStorage.setItem(MODELS_CACHE_KEY, JSON.stringify(all));
  } catch { /* private mode / quota */ }
}
function fetchProviders(at, { fresh = false } = {}) {
  const key = `${at}|${fresh ? "1" : "0"}`;
  if (providerInflight.has(key)) return providerInflight.get(key);
  const p = api("GET", `${at}/api/models${fresh ? "?fresh=1" : ""}`).then((res) => {
    const providers = Array.isArray(res?.providers) ? res.providers : [];
    if (providers.length) saveCachedProviders(at, providers);
    return providers;
  }).catch(() => null).finally(() => {
    if (providerInflight.get(key) === p) providerInflight.delete(key);
  });
  providerInflight.set(key, p);
  return p;
}
function preloadModels(at = "") {
  const cached = getCachedProviders(at);
  if (cached && Date.now() - cached.at < MODELS_CLIENT_TTL) return;
  fetchProviders(at);
}
const FAV_MODELS_KEY = "deck-fav-models";
function loadFavModels() {
  try {
    const raw = JSON.parse(localStorage.getItem(FAV_MODELS_KEY) || "[]");
    return new Set(Array.isArray(raw) ? raw : []);
  } catch { return new Set(); }
}
function saveFavModels(set) {
  try { localStorage.setItem(FAV_MODELS_KEY, JSON.stringify([...set])); } catch { /* private mode */ }
}
function svgEl(markup) {
  const wrap = document.createElement("span");
  wrap.className = "mpicon";
  wrap.setAttribute("aria-hidden", "true");
  wrap.innerHTML = markup;
  return wrap;
}
function providerSvg(id) {
  const icons = {
    all: '<svg viewBox="0 0 16 16" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><rect x="2.2" y="2.2" width="4.6" height="4.6" rx="1.1"/><rect x="9.2" y="2.2" width="4.6" height="4.6" rx="1.1"/><rect x="2.2" y="9.2" width="4.6" height="4.6" rx="1.1"/><rect x="9.2" y="9.2" width="4.6" height="4.6" rx="1.1"/></svg>',
    claude: '<svg viewBox="0 0 16 16" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><path d="M8 2v12M2.8 5l10.4 6M13.2 5L2.8 11"/></svg>',
    codex: '<svg viewBox="0 0 16 16" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.45" stroke-linejoin="round"><path d="M8 2.2l5 2.9v5.8L8 13.8l-5-2.9V5.1L8 2.2z"/><circle cx="8" cy="8" r="2.1"/></svg>',
    agy: '<svg viewBox="0 0 16 16" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"><path d="M8 2.2l1.6 4.2L13.8 8l-4.2 1.6L8 13.8l-1.6-4.2L2.2 8l4.2-1.6L8 2.2z"/></svg>',
    opencode: '<svg viewBox="0 0 16 16" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"><rect x="2.5" y="2.5" width="11" height="11" rx="2.4"/><rect x="5.7" y="5.7" width="4.6" height="4.6" rx="0.8"/></svg>',
    pi: '<svg viewBox="0 0 16 16" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.55" stroke-linecap="round"><path d="M3 4.5h10M5.8 4.5v7.5M10.4 4.5v5.8c0 1 .6 1.7 1.5 1.7"/></svg>',
  };
  return svgEl(icons[id] || '<svg viewBox="0 0 16 16" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.5"><circle cx="8" cy="8" r="5.2"/></svg>');
}
const EFFORT_SHORT = { low: "L", medium: "M", high: "H", xhigh: "XH", max: "Max", ultra: "U" };
const EFFORT_RE = /\s*\((low|medium|high|xhigh|max|ultra)\)\s*$/i;
function groupProviderModels(models) {
  const list = (models && models.length) ? models : [{ model: "", displayName: "Default" }];
  const grouped = [];
  const byBase = new Map();
  for (const m of list) {
    const rawLabel = m.displayName || m.model || "Default";
    const match = rawLabel.match(EFFORT_RE);
    if (match) {
      const baseName = rawLabel.replace(EFFORT_RE, "").trim();
      const eff = match[1].toLowerCase();
      let entry = byBase.get(baseName);
      if (!entry) {
        entry = { baseName, model: m.model || "", variants: [] };
        byBase.set(baseName, entry);
        grouped.push(entry);
      }
      entry.variants.push({ effort: eff, model: m.model || "", displayName: rawLabel });
    } else {
      grouped.push({ baseName: rawLabel, model: m.model || "", variants: null });
    }
  }
  const order = { low: 0, medium: 1, high: 2, xhigh: 3, max: 4, ultra: 5 };
  for (const g of grouped) {
    if (g.variants) g.variants.sort((a, b) => (order[a.effort] ?? 9) - (order[b.effort] ?? 9));
  }
  return grouped;
}
function vendorOf(m) {
  const id = m.model || "";
  if (id.includes("/")) {
    const v = id.split("/")[0].toLowerCase();
    const map = { anthropic: "Anthropic", openai: "OpenAI", google: "Google", meta: "Meta", qwen: "Qwen", deepseek: "DeepSeek", xai: "xAI", opencode: "OpenCode", mistral: "Mistral", moonshot: "Moonshot", zhipu: "Zhipu", stepfun: "StepFun", minimax: "MiniMax" };
    return map[v] || (v[0].toUpperCase() + v.slice(1));
  }
  return "Models";
}
function cleanModelTitle(name) {
  if (!name) return "Default";
  return name.includes("/") ? name.split("/").slice(1).join("/") : name;
}
async function openModelPicker(btn, ctx = null) {
  showHarness(false);
  closeAllPalettes();
  closeMenu();
  const c = ctx || ctxFromBtn(btn);
  const target = c.name, v = c.view, pop = c.pop;
  if (!target || !pop) { toast("No session open"); return; }
  const rid = `mp${Date.now()}`;
  const cur = sessions.find((x) => x.name === target);
  const curType = cur?.type || "";
  const curModelRaw = (c.msgbar?.querySelector('button[data-cmd="/model"]')?.dataset.raw || c.bar?.dataset.model || "").toLowerCase();
  const curEffortRaw = (c.msgbar?.querySelector('button[data-cmd="/effort"]')?.dataset.raw || "").toLowerCase();
  const at = hostBase(hostOf(target));
  if (c.isChat2) { setMenuReq({ rid, btn, pop, view: v, target, isChat2: true }); setMenuSession(target); }
  else { setMenuReq({ rid, btn }); setMenuSession(attached); }
  btn.setAttribute("aria-expanded", "true");
  pop.classList.add("mmpicker");
  const cached = getCachedProviders(at);
  let providers = cached?.providers || null;
  if (!providers || !providers.length) {
    pop.replaceChildren(h("div", { class: "mmnote" }, "Loading models…"));
    pop.hidden = false;
    placeMenu();
    providers = await fetchProviders(at);
  } else {
    pop.hidden = false;
  }
  if (menuReq?.rid !== rid) return;
  if (!providers || !providers.length) {
    pop.classList.remove("mmpicker");
    return openMenu(btn);
  }
  const orderProviders = (list) => [...list].sort((a, b) => (a.id === curType ? -1 : b.id === curType ? 1 : 0));
  let ordered = orderProviders(providers);
  const favs = loadFavModels();
  let activeProv = "all", query = "", focusIdx = -1;
  const expanded = new Set();
  const seedExpanded = () => {
    for (const p of ordered) {
      const g = groupProviderModels(p.models);
      if (p.id === curType || g.length <= 12) expanded.add(`p:${p.id}`);
    }
  };
  seedExpanded();
  const search = h("input", { class: "mpsearch", type: "search", placeholder: "Search models…", autocomplete: "off" });
  const refreshBtn = h("button", {
    type: "button",
    class: "mprefresh",
    title: "Refresh models",
    "aria-label": "Refresh models",
    onclick: async () => {
      refreshBtn.disabled = true;
      const fresh = await fetchProviders(at, { fresh: true });
      refreshBtn.disabled = false;
      if (menuReq?.rid !== rid || !fresh || !fresh.length) return;
      ordered = orderProviders(fresh);
      seedExpanded();
      render();
    },
  }, "↻");
  const head = h("div", { class: "mphead" },
    svgEl('<svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><circle cx="7" cy="7" r="4.6"/><path d="M10.6 10.6L14 14"/></svg>'),
    search, refreshBtn);
  const rail = h("div", { class: "mprail", role: "tablist", "aria-label": "Providers" });
  const list = h("div", { class: "mplist" });
  const foot = h("div", { class: "mpfoot", hidden: "" });
  const pickModel = (prov, modelId) => {
    closeMenu();
    const curTarget = c.isChat2 ? chat2Name : attached;
    const curView = c.isChat2 ? chat2View : chatView;
    const renderStatus = c.isChat2 ? renderChat2Status : renderStatusBar;
    if (isDraft(curTarget)) {
      const d = getDraft(curTarget);
      const baseLabel = AGENT_NAME[prov.id] || prov.name;
      const label = d?.computer ? (prov.id === "claude" ? "Computer" : `Computer (${baseLabel})`) : baseLabel;
      patchSession(curTarget, { type: prov.id, model: modelId || "", label, ...(prov.id !== curType ? { effort: "" } : {}) });
      if (prefs.agentlast && prov.id !== prefs.agent) saveSetting({ agent: prov.id }).catch(() => {});
      renderDraftStatus(curTarget);
      return;
    }
    if (prov.id === curType) {
      if (modelId) {
        if (!sendToCtx({ ...c, name: curTarget, view: curView }, `/model ${modelId}`)) toast("Chat not connected yet");
      } else {
        openMenu(btn);
      }
      return;
    }
    const prevStatus = curView?.lastStatus || null;
    const newLabel = AGENT_NAME[prov.id] || prov.name;
    patchSession(curTarget, { type: prov.id, label: newLabel, state: "your_turn" });
    if (curView && curView.name === curTarget) {
      setOptimisticWorking(curView, false);
      const optStatus = { t: "status", parts: [modelId || newLabel] };
      curView.lastStatus = optStatus;
      renderStatus(optStatus);
    }
    api("POST", `${at}/api/sessions/${encodeURIComponent(realName(curTarget))}/swap`, { agent: prov.id, model: modelId || "" })
      .then((res) => {
        clearSessionPatch(curTarget);
        if (res?.row) upsertSession(res.row, hostOf(curTarget));
        if (prefs.agentlast && prov.id !== prefs.agent) saveSetting({ agent: prov.id }).catch(() => {});
      })
      .catch((err) => {
        clearSessionPatch(curTarget);
        const liveView = c.isChat2 ? chat2View : chatView;
        if (liveView && liveView.name === curTarget && prevStatus) {
          liveView.lastStatus = prevStatus;
          renderStatus(prevStatus);
        }
        toast(err.message || "Could not switch agent");
        poll();
      });
  };
  const isCurrentEntry = (prov, entry) => {
    if (prov.id !== curType || !curModelRaw) return false;
    const norm = (s) => String(s || "").toLowerCase().replace(/[^a-z0-9]+/g, "");
    const target = norm(curModelRaw);
    if (entry.variants) {
      return entry.variants.some((v) => norm(v.model) === target || norm(v.model).startsWith(target)) || norm(entry.baseName) === target;
    }
    return norm(entry.model) === target || norm(entry.baseName) === target;
  };
  const defaultVariant = (entry) => {
    if (!entry.variants) return entry.model;
    const byCur = curEffortRaw && entry.variants.find((v) => v.effort === curEffortRaw);
    const byMed = entry.variants.find((v) => v.effort === "medium") || entry.variants.find((v) => v.effort === "high");
    return (byCur || byMed || entry.variants[0]).model;
  };
  const makeRow = (prov, entry, { showProvTag = false } = {}) => {
    const pickId = defaultVariant(entry);
    const favKey = `${prov.id}:${pickId || entry.baseName}`;
    const isFav = favs.has(favKey);
    const active = isCurrentEntry(prov, entry);
    const row = h("div", { class: `mprow${active ? " active" : ""}`, "data-pick": "1" },
      h("button", { type: "button", class: "mprowmain", onclick: () => pickModel(prov, pickId) },
        providerSvg(prov.id),
        h("span", { class: "mpname" }, cleanModelTitle(entry.baseName)),
        showProvTag ? h("span", { class: "mpprovtag" }, prov.name) : "",
        active ? h("span", { class: "mpcheck", "aria-label": "Current model" }, "✓") : ""),
      entry.variants ? h("span", { class: "mpefforts" }, ...entry.variants.map((v) => {
        const vActive = active && (curEffortRaw === v.effort || curModelRaw === v.model.toLowerCase());
        return h("button", {
          type: "button",
          class: `mpeff${vActive ? " on" : ""}`,
          title: `${entry.baseName} (${v.effort})`,
          onclick: (e) => { e.stopPropagation(); pickModel(prov, v.model); },
        }, EFFORT_SHORT[v.effort] || v.effort[0].toUpperCase());
      })) : "",
      h("button", {
        type: "button",
        class: `mpstar${isFav ? " on" : ""}`,
        title: isFav ? "Remove favorite" : "Pin to favorites",
        "aria-label": isFav ? "Remove favorite" : "Pin to favorites",
        onclick: (e) => {
          e.stopPropagation();
          if (favs.has(favKey)) favs.delete(favKey); else favs.add(favKey);
          saveFavModels(favs);
          render();
        },
      }, isFav ? "★" : "☆"));
    row._pick = () => pickModel(prov, pickId);
    return row;
  };
  const makeGroupHead = (key, title, count, isOpen, extra = null) => h("button", {
    type: "button",
    class: `mpgroup${isOpen ? " open" : ""}`,
    "aria-expanded": String(isOpen),
    onclick: () => { if (expanded.has(key)) expanded.delete(key); else expanded.add(key); render(); },
  },
    h("span", { class: "mpgtitle" }, title),
    extra || "",
    h("span", { class: "mpgmeta" },
      count != null ? h("span", { class: "mpgcount" }, String(count)) : "",
      h("span", { class: "mpgchev", "aria-hidden": "true" })));
  let visibleRows = [];
  const syncFocus = () => {
    visibleRows.forEach((r, i) => r.classList.toggle("kbd", i === focusIdx));
    if (focusIdx >= 0 && visibleRows[focusIdx]) visibleRows[focusIdx].scrollIntoView({ block: "nearest" });
  };
  const render = () => {
    const q = query.trim().toLowerCase();
    rail.replaceChildren(
      h("button", {
        type: "button",
        class: `mprailbtn${activeProv === "all" ? " on" : ""}`,
        title: "All providers",
        "aria-label": "All providers",
        onclick: () => { activeProv = "all"; focusIdx = -1; render(); },
      }, providerSvg("all")),
      ...ordered.map((p) => h("button", {
        type: "button",
        class: `mprailbtn${activeProv === p.id ? " on" : ""}${p.id === curType ? " cur" : ""}`,
        title: `${p.name}${p.id === curType ? " (current)" : ""}`,
        "aria-label": p.name,
        onclick: () => { activeProv = p.id; focusIdx = -1; render(); },
      }, providerSvg(p.id))));
    const nodes = [];
    let hiddenCount = 0;
    if (q) {
      let shown = 0;
      const MAX_SEARCH = 60;
      for (const p of ordered) {
        if (activeProv !== "all" && activeProv !== p.id) continue;
        const grouped = groupProviderModels(p.models);
        const matched = grouped.filter((entry) => {
          const hay = `${p.name} ${p.id} ${entry.baseName} ${entry.model} ${(entry.variants || []).map((v) => v.model).join(" ")}`.toLowerCase();
          return hay.includes(q);
        });
        if (!matched.length) continue;
        nodes.push(h("div", { class: "mpgroup static" },
          h("span", { class: "mpgtitle" }, p.name),
          h("span", { class: "mpgcount" }, String(matched.length))));
        for (const entry of matched) {
          if (shown >= MAX_SEARCH) { hiddenCount++; continue; }
          nodes.push(makeRow(p, entry));
          shown++;
        }
      }
    } else if (activeProv === "all") {
      // Favorites first
      const favEntries = [];
      for (const p of ordered) {
        for (const entry of groupProviderModels(p.models)) {
          const fk = `${p.id}:${defaultVariant(entry) || entry.baseName}`;
          if (favs.has(fk)) favEntries.push([p, entry]);
        }
      }
      if (favEntries.length) {
        nodes.push(h("div", { class: "mpgroup static" }, h("span", { class: "mpgtitle" }, "Favorites")));
        for (const [p, entry] of favEntries) nodes.push(makeRow(p, entry, { showProvTag: true }));
      }
      for (const p of ordered) {
        const grouped = groupProviderModels(p.models);
        const key = `p:${p.id}`;
        const isOpen = expanded.has(key);
        const isLarge = grouped.length > 20;
        nodes.push(makeGroupHead(key, p.name, grouped.length, isOpen, p.id === curType ? h("span", { class: "mmbadge" }, "current") : null));
        if (isOpen) {
          const cap = isLarge ? 12 : grouped.length;
          for (const entry of grouped.slice(0, cap)) nodes.push(makeRow(p, entry));
          if (grouped.length > cap) {
            hiddenCount += grouped.length - cap;
            nodes.push(h("button", {
              type: "button",
              class: "mpmore",
              onclick: () => { activeProv = p.id; render(); },
            }, `Browse all ${grouped.length} ${p.name} models ›`));
          }
        } else {
          hiddenCount += grouped.length;
        }
      }
    } else {
      const p = ordered.find((x) => x.id === activeProv);
      if (p) {
        const grouped = groupProviderModels(p.models);
        if (grouped.length > 20) {
          const byVendor = new Map();
          for (const entry of grouped) {
            const v = vendorOf(entry);
            if (!byVendor.has(v)) byVendor.set(v, []);
            byVendor.get(v).push(entry);
          }
          const vendors = [...byVendor.entries()].sort((a, b) => b[1].length - a[1].length);
          vendors.forEach(([vName, vItems], idx) => {
            const vKey = `v:${p.id}:${vName}`;
            if (idx < 2 && !expanded.has(`!${vKey}`)) expanded.add(vKey);
            const isOpen = expanded.has(vKey);
            nodes.push(h("button", {
              type: "button",
              class: `mpgroup${isOpen ? " open" : ""}`,
              "aria-expanded": String(isOpen),
              onclick: () => {
                if (expanded.has(vKey)) { expanded.delete(vKey); expanded.add(`!${vKey}`); }
                else { expanded.add(vKey); expanded.delete(`!${vKey}`); }
                render();
              },
            },
              h("span", { class: "mpgtitle" }, vName),
              h("span", { class: "mpgmeta" },
                h("span", { class: "mpgcount" }, String(vItems.length)),
                h("span", { class: "mpgchev", "aria-hidden": "true" }))));
            if (isOpen) {
              for (const entry of vItems) nodes.push(makeRow(p, entry));
            } else {
              hiddenCount += vItems.length;
            }
          });
        } else {
          nodes.push(h("div", { class: "mpgroup static" },
            h("span", { class: "mpgtitle" }, p.name),
            p.id === curType ? h("span", { class: "mmbadge" }, "current") : ""));
          for (const entry of grouped) nodes.push(makeRow(p, entry));
        }
      }
    }
    list.replaceChildren(...(nodes.length ? nodes : [h("div", { class: "mmnote" }, "No matching models")]));
    visibleRows = [...list.querySelectorAll('.mprow[data-pick="1"]')];
    if (focusIdx >= visibleRows.length) focusIdx = visibleRows.length - 1;
    syncFocus();
    if (hiddenCount > 0) {
      foot.hidden = false;
      foot.textContent = `${hiddenCount} more — search to find`;
    } else {
      foot.hidden = true;
    }
    placeMenu();
  };
  search.oninput = () => { query = search.value; focusIdx = query.trim() ? 0 : -1; render(); };
  search.onkeydown = (e) => {
    if (e.key === "ArrowDown" && visibleRows.length) {
      e.preventDefault();
      focusIdx = (focusIdx + 1) % visibleRows.length;
      syncFocus();
    } else if (e.key === "ArrowUp" && visibleRows.length) {
      e.preventDefault();
      focusIdx = focusIdx <= 0 ? visibleRows.length - 1 : focusIdx - 1;
      syncFocus();
    } else if (e.key === "Enter" && focusIdx >= 0 && visibleRows[focusIdx]) {
      e.preventDefault();
      visibleRows[focusIdx]._pick?.();
    }
  };
  const body = h("div", { class: "mpbody" }, rail, h("div", { class: "mpright" }, list, foot));
  pop.replaceChildren(head, body);
  render();
  search.focus();
  if (cached && Date.now() - cached.at >= MODELS_CLIENT_TTL) {
    fetchProviders(at).then((fresh) => {
      if (menuReq?.rid !== rid || !fresh || !fresh.length) return;
      if (JSON.stringify(fresh) === JSON.stringify(providers)) return;
      providers = fresh;
      ordered = orderProviders(fresh);
      seedExpanded();
      render();
    });
  }
}
function openStatusPopover(btn, ctx = null) {
  if (menuReq?.btn === btn) { closeMenu(); return; }
  showHarness(false);
  closeAllPalettes();
  closeMenu();
  const c = ctx || ctxFromBtn(btn);
  const info = statusInfo(c.view);
  if (!info || !c.pop) return;
  const rid = `st${Date.now()}`, pop = c.pop;
  if (c.isChat2) { setMenuReq({ rid, btn, pop, view: c.view, target: c.name, isChat2: true }); setMenuSession(c.name); }
  else { setMenuReq({ rid, btn }); setMenuSession(attached); }
  btn.setAttribute("aria-expanded", "true");
  pop.classList.add("mmstatus");
  const pct = parseContextPct(info.context);
  const rows = [];
  if (info.context.length || pct != null) {
    const label = info.context.map((x) => x.replace(/^(?:ctx|context)\s*/i, "")).join(" · ") || `${pct}% used`;
    rows.push(h("div", { class: "sthead" },
      h("span", { class: "stlabel" }, "Context"),
      h("span", { class: "stval" }, label)));
    if (pct != null) {
      rows.push(h("div", { class: "sttrack" },
        h("div", {
          class: `stfill${pct >= 90 ? " danger" : pct >= 70 ? " warn" : ""}`,
          style: `width: ${Math.min(100, Math.max(2, pct))}%`,
        })));
    }
  }
  const extra = [...(info.limits || []), ...(info.cost || [])];
  if (extra.length) {
    rows.push(h("div", { class: "stmeta" }, ...extra.map((t) => h("span", { class: "stchip" }, t))));
  }
  const effortRaw = (c.msgbar?.querySelector('button[data-cmd="/effort"]')?.dataset.raw || "").toLowerCase();
  const rest = [
    ...(info.folder ? [info.folder] : []),
    ...(info.host ? [info.host] : []),
    ...(info.other || []).filter((v) => v && v.toLowerCase() !== effortRaw),
  ];
  if (rest.length) {
    rows.push(h("div", { class: "stsub" }, rest.join(" · ")));
  }
  rows.push(h("div", { class: "stacts" },
    h("button", {
      type: "button",
      class: "stbtn",
      onclick: () => {
        closeMenu();
        if (!sendToCtx(c, "/compact")) toast("Chat not connected yet");
      },
    }, "Compact")));
  pop.replaceChildren(...rows);
  pop.hidden = false;
  placeMenu();
}
$("#statusring")?.addEventListener("click", (e) => openStatusPopover(e.currentTarget, paneCtx(false)));
$("#chat2statusring")?.addEventListener("click", (e) => openStatusPopover(e.currentTarget, paneCtx(true)));
async function openAttachPicker(btn, ctx = null) {
  if (menuReq?.btn === btn) { closeMenu(); return; }
  showHarness(false);
  closeAllPalettes();
  closeMenu();
  const c = ctx || ctxFromBtn(btn);
  const target = c.name, pop = c.pop;
  if (!target || !pop) return;
  const rid = `ap${Date.now()}`;
  if (c.isChat2) { setMenuReq({ rid, btn, pop, view: c.view, target, isChat2: true }); setMenuSession(target); }
  else { setMenuReq({ rid, btn }); setMenuSession(attached); }
  btn.setAttribute("aria-expanded", "true");
  let shelfExpanded = false, query = "", shelfLoading = false;
  const shelfWrap = h("div", { class: "mmlist", hidden: "" });
  const uploadBtn = h("button", {
    type: "button",
    class: "mmitem mmaction",
    onclick: () => { closeMenu(); c.upfile?.click(); },
  }, h("span", { class: "mmitemname" }, "Upload files from device…"));
  const shelfBtn = h("button", {
    type: "button",
    class: "mmitem",
    onclick: async () => {
      shelfExpanded = !shelfExpanded;
      shelfBtn.querySelector(".mmbadge").textContent = shelfExpanded ? "▾" : "▸";
      shelfWrap.hidden = !shelfExpanded;
      if (shelfExpanded) {
        pop.classList.add("mmwide");
        if (!shelfLive.length && !shelfLoading) {
          shelfLoading = true;
          shelfWrap.replaceChildren(h("div", { class: "mmnote" }, "Loading Shelf…"));
          placeMenu();
          await loadShelf();
          shelfLoading = false;
          if (menuReq?.rid !== rid) return;
        }
        renderShelf();
      } else {
        pop.classList.remove("mmwide");
        placeMenu();
      }
    },
  }, h("span", { class: "mmitemname" }, "Attach from Shelf"), h("span", { class: "mmbadge" }, "▸"));
  const search = h("input", { class: "mmsearch", type: "search", placeholder: "Filter shelf items…", autocomplete: "off" });
  const list = h("div", { class: "mmlist" });
  const kindIcon = (it) => it.kind === "doc" ? "📄" : it.kind === "link" ? "🔗" : "💬";
  const renderShelf = () => {
    const items = shelfLive.filter((x) => !x.deleted && x.kind !== "folder");
    const q = query.trim().toLowerCase();
    const matched = q ? items.filter((it) => `${it.title || ""} ${it.file?.name || ""} ${it.url || ""}`.toLowerCase().includes(q)) : items;
    const curAttaches = c.isChat2 ? (sessionAttaches.get(target) || []) : attachedItems;
    const rows = [];
    if (!matched.length) {
      rows.push(h("div", { class: "mmnote" }, items.length ? "No matching shelf items" : "Shelf is empty"));
    } else {
      for (const it of matched.slice(0, 40)) {
        const added = curAttaches.some((a) => a.id === it.id);
        const title = it.title || it.file?.name || (it.text || "").split("\n")[0].slice(0, 60) || "untitled";
        rows.push(h("button", {
          type: "button",
          class: `mmitem${added ? " added" : ""}`,
          onclick: () => { attachFromShelf(it.id, target); renderShelf(); toast(`Attached: ${title}`); },
        }, h("span", { class: "mmitemname" }, `${kindIcon(it)} ${title}`), added ? h("span", { class: "mmbadge" }, "added") : ""));
      }
    }
    list.replaceChildren(...rows);
    shelfWrap.replaceChildren(...(items.length > 4 ? [search] : []), list);
    placeMenu();
    if (items.length > 4 && document.activeElement !== search) search.focus();
  };
  search.oninput = () => { query = search.value; renderShelf(); };
  pop.replaceChildren(uploadBtn, shelfBtn, shelfWrap);
  pop.hidden = false;
  placeMenu();
}
function openChat2Harness(btn) {
  if (menuReq?.btn === btn) { closeMenu(); return; }
  showHarness(false);
  closeAllPalettes();
  closeMenu();
  const c = paneCtx(true);
  const target = c.name, pop = c.pop;
  if (!target || !pop) return;
  const cur = sessions.find((x) => x.name === target);
  const rid = `h2${Date.now()}`;
  setMenuReq({ rid, btn, pop, view: c.view, target, isChat2: true }); setMenuSession(target);
  btn.setAttribute("aria-expanded", "true");
  const item = (label, fn) => h("button", { type: "button", onclick: () => { closeMenu(); fn(); } }, label);
  const rows = [
    item("Compact", () => { if (!sendToCtx(c, "/compact")) toast("Chat not connected yet"); }),
    item("Resume", () => {
      const b = document.createElement("button");
      b.dataset.cmd = "/resume";
      Object.assign(b, { _menuCtx: c, getBoundingClientRect: () => btn.getBoundingClientRect(), closest: () => null });
      openMenu(b);
    }),
    item("New", () => { if (!sendToCtx(c, "/new")) toast("Chat not connected yet"); }),
  ];
  if (cur?.type === "opencode") rows.push(item("Sampling", () => openSamplingFor(target)));
  rows.push(
    item("Project", () => openProjectFor(target)),
    item("Restart", () => restartSession(target)),
    item("Copy text", () => copySessionText(target)),
  );
  if (cur && cur.chat && AGENT_TYPES.includes(cur.type) && cur.type !== "agy") {
    rows.push(item("Move host", () => openMoveHostFor(target)));
  }
  pop.replaceChildren(...rows);
  pop.hidden = false;
  placeMenu();
}
$("#chat2harnessbtn")?.addEventListener("click", (e) => openChat2Harness(e.currentTarget));
const menuCache = new Map();
const pendingMenuPicks = new Map();
const MENU_CACHE_KEY = "deck-menu-cache";
function readStoredMenus() {
  try {
    const raw = JSON.parse(localStorage.getItem(MENU_CACHE_KEY) || "{}");
    return raw && typeof raw === "object" ? raw : {};
  } catch { return {}; }
}
function menuCacheKey(btn, target = attached) {
  const cmd = btn?.dataset?.cmd || "";
  if (cmd === "/resume") return `resume|${target || ""}`;
  const cur = sessions.find((x) => x.name === target);
  return `${hostOf(target) || "local"}|${cur?.type || ""}|${cmd}`;
}
function getCachedMenu(key) {
  let hit = menuCache.get(key);
  if (hit) return hit;
  const stored = readStoredMenus()[key];
  if (stored && Array.isArray(stored.options) && stored.options.length) {
    hit = { title: stored.title || "", options: stored.options, at: Number(stored.at) || 0 };
    menuCache.set(key, hit);
    return hit;
  }
  return null;
}
function saveCachedMenu(key, title, options) {
  const entry = { title: title || "", options: [...options], at: Date.now() };
  menuCache.set(key, entry);
  try {
    const all = readStoredMenus();
    all[key] = entry;
    // Cap stored keys so localStorage stays compact across many sessions.
    const keys = Object.keys(all);
    if (keys.length > 48) {
      keys.sort((a, b) => (all[a]?.at || 0) - (all[b]?.at || 0));
      for (const old of keys.slice(0, keys.length - 48)) delete all[old];
    }
    localStorage.setItem(MENU_CACHE_KEY, JSON.stringify(all));
  } catch { /* private mode / quota */ }
}
function renderMenuOptions(pop, req, title, options) {
  const sig = `${title || ""}\0${options.join("\0")}`;
  if (pop.dataset.sig === sig && pop.querySelector("button")) return;
  pop.dataset.sig = sig;
  pop.replaceChildren(
    ...(title ? [h("div", { class: "mmtitle" }, title)] : []),
    ...options.map((o) => h("button", { type: "button", onclick: () => {
      const targetView = req.view || chatView;
      if (req.liveId) {
        if (!queueChatPayload(targetView, { t: "answer", id: req.liveId, value: o })) return toast("Chat not connected yet");
      } else {
        pendingMenuPicks.set(req.rid, { value: o, cacheKey: req.cacheKey, view: targetView, at: Date.now() });
      }
      closeMenu();
    } }, o.trim())),
  );
  placeMenu();
}
function openMenu(btn) {
  showHarness(false);
  closeSlash();
  closeMenu();
  const ctx = btn?._menuCtx || (btn?.closest?.("#chat2say") ? paneCtx(true) : null);
  const cmd = btn?.dataset?.cmd || "";
  const target = ctx?.name ?? attached;
  const v = ctx?.view ?? chatView;
  const pop = ctx?.pop ?? $("#msgmenu");
  const isChat2 = Boolean(ctx?.isChat2);
  if (isDraft(target)) {
    if (cmd === "/model") { openModelPicker(btn, ctx); return; }
    if (cmd === "/effort" || cmd === "/thinking") {
      const d = getDraft(target);
      const req = { rid: `dm${Date.now()}`, btn, pop, view: v, target, isChat2, cacheKey: "", liveId: null, answered: true };
      setMenuReq(req); setMenuSession(target);
      btn.setAttribute("aria-expanded", "true");
      pop.dataset.sig = "";
      const levels = AGENTS.find((a) => a.id === d?.type)?.effort || [];
      if (levels.length) {
        pop.replaceChildren(
          h("div", { class: "mmtitle" }, "Effort"),
          ...levels.map((lvl) => h("button", { type: "button", onclick: () => {
            patchSession(target, { effort: lvl });
            renderDraftStatus(target);
            closeMenu();
          } }, lvl)),
        );
      } else {
        pop.replaceChildren(h("div", { class: "mmnote" }, "No effort options for this agent"));
      }
      pop.hidden = false;
      placeMenu();
      return;
    }
  }
  const rid = `m${Date.now()}`;
  const payload = { t: "menu", text: cmd, rid };
  if (!queueChatPayload(v, payload)) { toast("Chat not connected yet"); return; }
  const cacheKey = menuCacheKey(btn, target);
  const req = { rid, btn, pop, view: v, target, isChat2, cacheKey, liveId: null, answered: false };
  setMenuReq(req); setMenuSession(target);
  btn.setAttribute("aria-expanded", "true");
  pop.dataset.sig = "";
  const cached = getCachedMenu(cacheKey);
  if (cached?.options?.length) {
    pop.hidden = false;
    renderMenuOptions(pop, req, cached.title, cached.options);
  } else {
    pop.replaceChildren(h("div", { class: "mmnote" }, "…"));
    pop.hidden = false;
    placeMenu();
  }
  if (isDraft(target)) {
    materializeDraft(target, { text: "" }).then((real) => {
      if (!real) {
        const i = v?.outbox?.indexOf(payload) ?? -1;
        if (i >= 0) v.outbox.splice(i, 1);
        if (menuReq?.rid === rid) closeMenu();
      }
    });
  }
  setTimeout(() => {
    if (pendingMenuPicks.has(rid)) pendingMenuPicks.delete(rid);
    if (menuReq?.rid === rid && !menuReq.answered && !pop.querySelector("button")) {
      pop.replaceChildren(h("div", { class: "mmnote" }, "No answer: Harness → Restart gives this chat the menus"));
      placeMenu();
    }
  }, 30000);
}
function fillMenu(ev) {
  const pending = pendingMenuPicks.get(ev.rid);
  if (pending) {
    pendingMenuPicks.delete(ev.rid);
    if (pending.cacheKey && ev.options?.length) saveCachedMenu(pending.cacheKey, ev.title || "", ev.options);
    const sock = pending.view?.socket || ws;
    if (ev.id && ev.options?.length && sock?.readyState === 1) {
      const exact = ev.options.find((o) => o === pending.value) || ev.options.find((o) => o.trim() === pending.value.trim());
      if (exact) sock.send(JSON.stringify({ t: "answer", id: ev.id, value: exact }));
    }
  }
  if (!menuReq || menuReq.rid !== ev.rid) return;
  menuReq.answered = true;
  menuReq.liveId = ev.id || null;
  const pop = menuReq.pop || $("#msgmenu");
  if (ev.options?.length) {
    if (menuReq.cacheKey) saveCachedMenu(menuReq.cacheKey, ev.title || "", ev.options);
    renderMenuOptions(pop, menuReq, ev.title || "", ev.options);
  } else {
    pop.dataset.sig = "";
    pop.replaceChildren(h("div", { class: "mmnote" }, ev.message || "Nothing to choose from"));
    placeMenu();
  }
}
function placeMenu() {
  const { btn, pop: reqPop } = menuReq || {}, pop = reqPop || $("#msgmenu"), box = pop?.parentElement;
  if (!btn || !pop || !box) return;
  const b = btn.getBoundingClientRect(), o = box.getBoundingClientRect();
  const right = !!btn.closest?.(".mbr") && wide.matches, l = (b.left - o.left) / uiZoom(), r = (o.right - b.right) / uiZoom();
  pop.style.left = right ? "auto" : `${Math.max(0, l)}px`;
  pop.style.right = right ? `${Math.max(0, r)}px` : "auto";
  if (right) {
    const overL = (o.left - pop.getBoundingClientRect().left) / uiZoom();
    if (overL > 0) pop.style.right = `${Math.max(0, r - overL)}px`;
  } else {
    const over = (pop.getBoundingClientRect().right - o.right) / uiZoom();
    if (over > 0) pop.style.left = `${Math.max(0, l - over)}px`;
  }
}
function closeMenu() {
  for (const pop of [menuReq?.pop, $("#msgmenu"), $("#chat2msgmenu")]) {
    if (!pop) continue;
    pop.hidden = true;
    pop.classList.remove("mmwide", "mmpicker", "mmstatus");
  }
  menuReq?.btn?.setAttribute?.("aria-expanded", "false");
  setMenuReq(null);
}
function showHarness(on) {
  if (on) { closeMenu(); closeSlash(); }
  const cur = sessions.find((x) => x.name === attached);
  const isAgy = cur?.type === "agy";
  const hasMode = Boolean(cur?.type && cur.type !== "pi");
  const isOrch = isAgy && !!chatView?.orchestrator;
  for (const b of document.querySelectorAll("#harness .chatonly")) {
    b.hidden = !chatView
      || (b.classList.contains("agyonly") && !isAgy)
      || (b.classList.contains("modeonly") && !hasMode)
      || (b.classList.contains("orchonly") && !isOrch)
      || (b.classList.contains("noorch") && isOrch);
  }
  $("#sampling").hidden = cur?.type !== "opencode";
  $("#harness").hidden = !on;
  $("#harnessbtn").setAttribute("aria-expanded", on);
}
$("#harnessbtn").onclick = () => showHarness($("#harness").hidden);
async function openSamplingFor(target) {
  showHarness(false);
  if (!target) return;
  const at = hostBase(hostOf(target)), f = $("#sampform").elements;
  $("#samperr").textContent = "";
  $("#samphost").textContent = hostOf(target);
  try {
    const { sampling = {} } = await api("GET", `${at}/api/settings`);
    for (const a of ["plan", "build"]) for (const k of ["temperature", "top_p", "top_k"]) f[`${a}-${k}`].value = sampling[a]?.[k] ?? "";
  } catch (err) { toast(err.message); return; }
  $("#sampdlg").dataset.at = at;
  $("#sampdlg").showModal();
}
$("#sampling").onclick = () => openSamplingFor(attached);
$("#sampform").addEventListener("change", async (e) => {
  const [agent, k] = e.target.name.split("-");
  $("#samperr").textContent = "";
  try {
    await api("PUT", `${$("#sampdlg").dataset.at}/api/settings`, { sampling: { [agent]: { [k]: e.target.value.trim() } } });
  } catch (err) { $("#samperr").textContent = err.message; }
});
$("#sampform").onsubmit = (e) => { e.preventDefault(); document.activeElement?.blur(); };
$("#sampclose").onclick = () => $("#sampdlg").close();
function openProjectFor(target) {
  showHarness(false);
  if (!target) return;
  const known = new Set([...sessions.map((s) => s.project), ...shelfLive.filter((x) => x.main).map((x) => x.project)].filter(Boolean));
  $("#projlist").replaceChildren(...[...known].sort().map((p) => h("option", { value: p })));
  $("#projform").elements.project.value = sessions.find((x) => x.name === target)?.project || "";
  $("#projerr").textContent = "";
  $("#projdlg").dataset.name = target;
  $("#projdlg").showModal();
}
$("#projectbtn").onclick = () => openProjectFor(attached);
async function saveProject(value) {
  const target = $("#projdlg").dataset.name;
  const v = value.trim(), body = /^([~/]|[A-Za-z]:[\\/])/.test(v) ? { folder: v } : { project: v };
  if (isDraft(target)) {
    patchSession(target, body.folder ? { cwd: body.folder, folder: body.folder } : { project: body.project });
    $("#projdlg").close();
    return;
  }
  try {
    await api("PUT", `/api/sessions/${encodeURIComponent(target)}/project`, body);
  } catch (err) { $("#projerr").textContent = err.message; return; }
  $("#projdlg").close();
  poll();
}
$("#projform").onsubmit = (e) => { e.preventDefault(); saveProject(e.target.elements.project.value); };
$("#projreset").onclick = () => saveProject("");
$("#projclose").onclick = () => $("#projdlg").close();

// ---- Harness actions ----
async function restartSession(target) {
  showHarness(false);
  if (!target) return toast("No session open");
  if (isDraft(target)) return toast("Send a message first to start this chat");
  try { await api("POST", `/api/sessions/${encodeURIComponent(target)}/restart`); toast("Restarting…"); }
  catch (e) { toast(e.message); }
}
async function copySessionText(target) {
  showHarness(false);
  if (!target) return toast("No session open");
  if (isDraft(target)) return toast("Nothing in this chat yet");
  try {
    const { text } = await api("GET", `/api/sessions/${encodeURIComponent(target)}/text`);
    const body = $("#copybody");
    body.value = text;
    $("#copy").showModal();
    body.scrollTop = body.scrollHeight;
  } catch (e) { toast(e.message); }
}
async function openMoveHostFor(target) {
  showHarness(false);
  const s = sessions.find((x) => x.name === target);
  if (s?.draft) return toast("Send a first message before moving hosts");
  if (!s || !s.chat || !AGENT_TYPES.includes(s.type) || s.type === "agy") return toast("Move host works in agent chats (except Gemini)");
  await loadHosts();
  const others = hostList.filter((x) => x.name !== s.host);
  $("#movehost").dataset.name = target;
  renderList($("#movelist"), others.map((x) => hostRow({ title: x.name, sub: x.aka || null, onclick: () => moveTo(x.name, target) })), "No other hosts.");
  $("#movehost").showModal();
}
$("#restartagent").onclick = () => restartSession(attached);
$("#copytext").onclick = () => copySessionText(attached);
$("#movesess").onclick = () => openMoveHostFor(attached);
async function moveTo(host, target = $("#movehost").dataset.name || attached) {
  const name = target;
  $("#movelist").replaceChildren(h("p", { class: "hint" }, `Moving to ${host}…`));
  try {
    const r = await api("POST", `/api/sessions/${encodeURIComponent(name)}/move`, { host });
    $("#movehost").close();
    toast(`Moved to ${host}: open it there${r.warning ? `. ${r.warning}` : ""}`);
    await poll(); loadTabTrash();
  } catch (e) { $("#movehost").close(); toast(e.message); }
}
$("#moveclose").onclick = () => $("#movehost").close();
document.addEventListener("selectionchange", () => {
  const body = $("#copybody");
  if ($("#copy").open) $("#copyall").textContent = body.selectionEnd > body.selectionStart ? "Copy selection" : "Copy all";
});
$("#copyall").onclick = async () => {
  const body = $("#copybody");
  const part = body.selectionEnd > body.selectionStart ? body.value.slice(body.selectionStart, body.selectionEnd) : body.value;
  try {
    await copyText(part);
    toast(part === body.value ? "Copied all" : "Copied selection");
  } catch { toast("Can't copy"); }
};
document.addEventListener("pointerdown", (ev) => {
  if (!$("#harness").hidden && !ev.target.closest("#harness, #harnessbtn")) showHarness(false);
  if (menuReq && !ev.target.closest("#msgmenu, #chat2msgmenu, .msgbar button[data-cmd], #upbtn, #chat2upbtn, #statusring, #chat2statusring, #chat2harnessbtn")) closeMenu();
  if (!$("#slashmenu")?.hidden && !ev.target.closest("#slashmenu, #msg")) closePalette("main");
  if (!$("#chat2slashmenu")?.hidden && !ev.target.closest("#chat2slashmenu, #chat2msg")) closePalette("chat2");
});
document.addEventListener("keydown", (ev) => {
  if (ev.key === "Escape") {
    if (!$("#slashmenu")?.hidden || !$("#chat2slashmenu")?.hidden) { closeAllPalettes(); return; }
    if (menuReq) { closeMenu(); return; }
    if (!$("#harness").hidden) { showHarness(false); return; }
    if (document.querySelector("dialog[open]")) return;
    if (hasOpenBtw()) { dismissOpenBtw(); }
  }
});

// ---- / slash commands, skills & @ session mentions palette ----
const SLASH_SKILLS_KEY = "deck-slash-skills";
const SLASH_COMMANDS = [
  { name: "btw", desc: "Ask a quick side question without adding to chat history" },
  { name: "model", desc: "Switch model or agent", menu: true },
  { name: "effort", desc: "Set reasoning effort", agents: ["claude", "codex", "agy", "opencode"], menu: true },
  { name: "thinking", desc: "Set thinking level", agents: ["pi"], menu: true },
  { name: "mode", desc: "Switch permission or interaction mode", agents: ["agy", "claude", "codex", "opencode", "acp"], menu: true },
  { name: "compact", desc: "Compact conversation context" },
  { name: "resume", desc: "Resume an earlier conversation", menu: true },
  { name: "new", desc: "Start a fresh conversation in this tab" },
  { name: "clear", desc: "Clear conversation and start fresh", agents: ["claude"] },
  { name: "plan", desc: "Step-by-step planning mode", agents: ["agy", "claude", "opencode"] },
  { name: "goal", desc: "Autonomous long-running goal mode", agents: ["agy", "codex"] },
  { name: "grill-me", desc: "Interactive design interview to align on a plan", agents: ["agy"] },
  { name: "boost", desc: "Deep thinking, multiple perspectives, and rigorous verification", agents: ["agy"] },
  { name: "learn", desc: "Persist a correction or setup behavior for future tasks", agents: ["agy"] },
  { name: "schedule", desc: "Set a one-time timer or recurring cron schedule", agents: ["agy"] },
  { name: "browser", desc: "Web browsing and interactive web app tasks", agents: ["agy"] },
  { name: "teamwork", desc: "Coordinate a team of autonomous agents", agents: ["agy"] },
  { name: "planner", desc: "Choose Orchestrator planner model", agents: ["agy"], menu: true },
  { name: "executor", desc: "Choose Orchestrator executor model", agents: ["agy"], menu: true },
  { name: "orchestrator", desc: "Inspect or toggle Orchestrator mode", agents: ["agy"] },
];
let slashSkills = [], slashLoadedAt = 0, slashInflight = null;
const paletteState = {
  main: { mode: "", items: [], idx: 0, range: null },
  chat2: { mode: "", items: [], idx: 0, range: null },
};
try {
  const cached = JSON.parse(localStorage.getItem(SLASH_SKILLS_KEY) || "null");
  if (Array.isArray(cached)) slashSkills = cached;
} catch { /* defaults */ }
function invalidateSlashSkills() {
  slashLoadedAt = 0;
  try { localStorage.removeItem(SLASH_SKILLS_KEY); } catch { /* private mode */ }
}
function refreshSlashSkills() {
  if (slashInflight || Date.now() - slashLoadedAt < 60e3) return slashInflight;
  slashInflight = api("GET", "/api/skills?all=1").then((res) => {
    if (Array.isArray(res?.skills)) {
      slashSkills = res.skills;
      slashLoadedAt = Date.now();
      try { localStorage.setItem(SLASH_SKILLS_KEY, JSON.stringify(slashSkills)); } catch { /* private mode */ }
      if (!$("#slashmenu")?.hidden || (document.activeElement === $("#msg") && $("#msg")?.value.startsWith("/"))) updatePalette("main");
      if (!$("#chat2slashmenu")?.hidden || (document.activeElement === $("#chat2msg") && $("#chat2msg")?.value.startsWith("/"))) updatePalette("chat2");
    }
  }).catch(() => {}).finally(() => { slashInflight = null; });
  return slashInflight;
}
function paletteCtx(key = "main") {
  return key === "chat2"
    ? { key: "chat2", box: $("#chat2msg"), pop: $("#chat2slashmenu"), msgbar: $("#chat2say .msgbar"),
      target: chat2Name, active: Boolean(chat2View), sync: syncChat2HasText }
    : { key: "main", box: $("#msg"), pop: $("#slashmenu"), msgbar: $("#msgbar"),
      target: attached, active: Boolean(chatView), sync: syncHasText };
}
function closePalette(key = "main") {
  const { pop } = paletteCtx(key);
  if (pop) pop.hidden = true;
  paletteState[key] = { mode: "", items: [], idx: 0, range: null };
}
function closeAllPalettes() { closePalette("main"); closePalette("chat2"); }
function closeSlash() { closePalette("main"); }
function closeChat2Palette() { closePalette("chat2"); }
function findMentionQuery(val, caret) {
  const head = val.slice(0, caret);
  const m = /(?:^|[\s(\[])@([^\s@]*)$/.exec(head);
  if (!m) return null;
  return { q: m[1], start: caret - m[1].length - 1, end: caret };
}
function mentionHandle(s, curHost) {
  const r = realName(s.name);
  return s.host && curHost && s.host !== curHost ? `${s.host}/${r}` : r;
}
function mentionCandidates(targetSession, query) {
  const q = (query || "").toLowerCase();
  const curHost = hostOf(targetSession || "") || HOME_HOST;
  const list = sessions.filter((s) => s && !s.draft && !isDraft(s.name) && s.name !== targetSession);
  const multiHost = new Set(list.map((s) => s.host)).size > 1;
  const rows = [];
  for (const s of list) {
    const handle = mentionHandle(s, curHost);
    const title = s.title || s.label || handle;
    const folder = (s.project || s.cwd || "").replace(/[\\/]+$/, "").split(/[\\/]/).pop() || "";
    const agent = AGENT_NAME[s.type] || s.type || "";
    const hLabel = s.host ? hostLabel(s.host) : "";
    const hay = `${handle} ${realName(s.name)} ${s.name} ${title} ${s.label || ""} ${s.type || ""} ${agent} ${s.host || ""} ${hLabel} ${folder}`.toLowerCase();
    if (q && !hay.includes(q)) continue;
    const prefix = handle.toLowerCase().startsWith(q) || title.toLowerCase().startsWith(q) ? 0 : 1;
    const liveRank = s.offline ? 2 : s.running ? 0 : 1;
    const typeRank = s.type === "terminal" ? 1 : 0;
    const hostRank = s.host === curHost ? 0 : 1;
    const desc = folder && !title.toLowerCase().includes(folder.toLowerCase()) ? `${title} · ${folder}` : title;
    const meta = [agent, multiHost ? hLabel : "", s.offline ? "offline" : s.state === "working" ? "working" : ""].filter(Boolean).join(" · ");
    rows.push({ kind: "session", session: s, name: handle, handle, desc, source: meta, _r: [liveRank, typeRank, prefix, hostRank, -(s.created || 0)] });
  }
  rows.sort((a, b) => {
    for (let i = 0; i < a._r.length; i++) if (a._r[i] !== b._r[i]) return a._r[i] - b._r[i];
    return a.handle.localeCompare(b.handle);
  });
  return rows.slice(0, 24);
}
function withMentions(text, targetSession) {
  if (!text || !text.trim() || !targetSession) return text;
  if (/^\/(?:btw|model|effort|thinking|mode|compact|resume|new|clear|planner|executor|orchestrator|orch|goal)(?:\s|$)/i.test(text.trim())) return text;
  const curHost = hostOf(targetSession) || HOME_HOST;
  const pool = sessions.filter((s) => s && !s.draft && !isDraft(s.name) && s.name !== targetSession);
  if (!pool.length) return text;
  const re = /(?:^|[\s(\[])@([^\s@,;:!?)}\]]+)/g;
  const found = [];
  const seen = new Set();
  for (const m of text.matchAll(re)) {
    const token = m[1], low = token.toLowerCase();
    let hit = pool.find((s) => s.name === token)
      || pool.find((s) => s.host === curHost && realName(s.name) === token)
      || pool.find((s) => s.name.toLowerCase() === low)
      || pool.find((s) => s.host === curHost && realName(s.name).toLowerCase() === low);
    if (!hit) {
      const any = pool.filter((s) => realName(s.name).toLowerCase() === low);
      if (any.length === 1) hit = any[0];
    }
    if (hit && !seen.has(hit.name)) {
      seen.add(hit.name);
      found.push({ token, session: hit });
    }
  }
  if (!found.length) return text;
  const parts = found.map(({ token, session: s }) => {
    const rname = realName(s.name);
    const sameHost = hostOf(s.name) === curHost;
    const apiPath = sameHost ? `/api/agent/sessions/${rname}` : `/peer/${s.host}/api/agent/sessions/${rname}`;
    const title = (s.title || s.label || rname).replace(/[\r\n]+/g, " ").replace(/"/g, "'");
    const folder = s.project || s.cwd || "";
    const state = s.offline ? "offline" : (s.state || (s.running ? "running" : "idle"));
    const routes = s.type === "terminal"
      ? `read GET ${apiPath}`
      : `read GET ${apiPath}, send POST ${apiPath}/send`;
    return `@${token} -> "${title}" (${s.type}, ${state}, host ${s.host}${folder ? `, folder ${folder}` : ""}, ${routes})`;
  });
  const gate = prefs.sessionagents ? "" : '; note: "Agents can see sessions" is off in Deck Settings';
  return `${text.trim()}\n\n[Deck: mentioned sessions: ${parts.join("; ")}${gate}]`;
}
function applyPaletteItem(key, item, { openPop = false } = {}) {
  const { box, msgbar, sync } = paletteCtx(key);
  const st = paletteState[key];
  const range = st.range;
  closePalette(key);
  if (!item || !box) return;
  if (item.kind === "session" && range) {
    const before = box.value.slice(0, range.start);
    const after = box.value.slice(range.end);
    const sep = after.startsWith(" ") ? "" : " ";
    box.value = `${before}@${item.handle}${sep}${after}`;
    box.focus();
    const pos = before.length + 1 + item.handle.length + 1;
    box.setSelectionRange(pos, pos);
    fitMsg(box);
    sync();
    if (key === "chat2") { resetHistoryNav("chat2"); keepChat2Draft(); } else { resetHistoryNav("main"); keepDraft(); }
    return;
  }
  if (openPop && item.menu && (key === "chat2" ? chat2View : chatShell)) {
    const btn = msgbar?.querySelector(`button[data-cmd="/${item.name}"]`);
    if (btn && !btn.hidden) {
      box.value = "";
      fitMsg(box);
      sync();
      if (key === "chat2") { resetHistoryNav("chat2"); keepChat2Draft(); } else { resetHistoryNav("main"); keepDraft(); }
      btn.click();
      return;
    }
  }
  const rest = box.value.replace(/^\/[^\s]*/, "");
  box.value = `/${item.name}${rest.startsWith(" ") ? rest : ` ${rest.trimStart()}`}`;
  box.focus();
  const pos = item.name.length + 2;
  box.setSelectionRange(pos, pos);
  fitMsg(box);
  sync();
  if (key === "chat2") { resetHistoryNav("chat2"); keepChat2Draft(); } else { resetHistoryNav("main"); keepDraft(); }
}
function applySlashItem(item, opts = {}) { return applyPaletteItem("main", item, opts); }
function renderPalette(key, groups, { mode, range = null }) {
  const { pop } = paletteCtx(key);
  if (!pop) return;
  const items = groups.flatMap((g) => g.list);
  if (!items.length) { closePalette(key); return; }
  const st = paletteState[key];
  st.mode = mode;
  st.items = items;
  st.range = range;
  if (st.idx >= items.length) st.idx = 0;
  const nodes = [];
  let flatIdx = 0;
  for (const { label, list, prefix } of groups) {
    if (!list.length) continue;
    nodes.push(h("div", { class: "slashsec" }, label));
    for (const item of list) {
      const idx = flatIdx++;
      nodes.push(h("button", {
        type: "button",
        role: "option",
        class: `slashrow${idx === st.idx ? " on" : ""}`,
        "aria-selected": String(idx === st.idx),
        onmousedown: (e) => e.preventDefault(),
        onclick: () => applyPaletteItem(key, item, { openPop: true }),
      },
        h("span", { class: "slashcmd" }, `${prefix}${item.name}`),
        h("span", { class: "slashdesc" }, item.desc || item.description || ""),
        item.source ? h("span", { class: "slashsrc" }, item.source) : ""));
    }
  }
  pop.replaceChildren(...nodes);
  if (key === "main") showHarness(false);
  closeMenu();
  pop.hidden = false;
  pop.querySelector(".slashrow.on")?.scrollIntoView({ block: "nearest" });
}
function updatePalette(key = "main") {
  const { box, target, active } = paletteCtx(key);
  if (!box || !active) { closePalette(key); return; }
  const val = box.value;
  const caret = box.selectionStart ?? val.length;
  const head = val.slice(0, caret);
  const sm = /^\/([a-z0-9_-]*)$/i.exec(head);
  if (sm) {
    refreshSlashSkills();
    const q = sm[1].toLowerCase();
    const curType = sessions.find((x) => x.name === target)?.type || "";
    const match = (it) => !q || it.name.toLowerCase().includes(q) || (it.desc || it.description || "").toLowerCase().includes(q);
    const rank = (it) => (it.name.toLowerCase().startsWith(q) ? 0 : 1);
    const cmds = SLASH_COMMANDS
      .filter((c) => (!c.agents || !curType || c.agents.includes(curType)) && match(c))
      .sort((a, b) => rank(a) - rank(b) || a.name.localeCompare(b.name));
    const disabled = new Set(prefs.disabled_skills || []);
    const skills = slashSkills
      .filter((s) => !disabled.has(s.name) && !cmds.some((c) => c.name === s.name) && match(s))
      .sort((a, b) => rank(a) - rank(b) || a.name.localeCompare(b.name))
      .slice(0, 24);
    paletteState[key].idx = 0;
    renderPalette(key, [
      { label: "Commands", list: cmds, prefix: "/" },
      { label: "Skills", list: skills, prefix: "/" },
    ], { mode: "slash" });
    return;
  }
  const mm = findMentionQuery(val, caret);
  if (mm) {
    const list = mentionCandidates(target, mm.q);
    paletteState[key].idx = 0;
    renderPalette(key, [{ label: "Sessions", list, prefix: "@" }], { mode: "mention", range: mm });
    return;
  }
  closePalette(key);
}
function handlePaletteKey(key, ev) {
  const { pop } = paletteCtx(key);
  const st = paletteState[key];
  if (!pop || pop.hidden || !st.items.length) return false;
  if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
    ev.preventDefault();
    st.idx = (st.idx + (ev.key === "ArrowDown" ? 1 : st.items.length - 1)) % st.items.length;
    const rows = [...pop.querySelectorAll(".slashrow")];
    rows.forEach((r, i) => { r.classList.toggle("on", i === st.idx); r.setAttribute("aria-selected", String(i === st.idx)); });
    rows[st.idx]?.scrollIntoView({ block: "nearest" });
    return true;
  }
  if (ev.key === "Tab" || (ev.key === "Enter" && !ev.shiftKey && !ev.ctrlKey && !ev.metaKey)) {
    ev.preventDefault();
    applyPaletteItem(key, st.items[st.idx], { openPop: ev.key === "Enter" });
    return true;
  }
  if (ev.key === "Escape") {
    ev.preventDefault();
    closePalette(key);
    return true;
  }
  return false;
}
function updateSlash() { return updatePalette("main"); }
function updateChat2Palette() { return updatePalette("chat2"); }
function handleChat2PaletteKey(ev) { return handlePaletteKey("chat2", ev); }
function insertSkillIntoChat(skillName, pane = "main") {
  const isChat2 = pane === "chat2";
  const box = isChat2 ? $("#chat2msg") : $("#msg");
  const active = isChat2 ? Boolean(chat2View && chat2Name) : Boolean(chatView && attached);
  if (!box || !active) { toast("Open a chat first"); return false; }
  const token = `/${skillName}`;
  const val = box.value;
  const focused = document.activeElement === box;
  if (!val.trim()) {
    box.value = `${token} `;
    box.focus();
    box.setSelectionRange(box.value.length, box.value.length);
  } else if (focused) {
    const start = box.selectionStart ?? val.length;
    const end = box.selectionEnd ?? start;
    const before = val.slice(0, start), after = val.slice(end);
    const lead = before && !/\s$/.test(before) ? " " : "";
    const trail = after.startsWith(" ") ? "" : " ";
    box.value = `${before}${lead}${token}${trail}${after}`;
    const pos = before.length + lead.length + token.length + 1;
    box.focus();
    box.setSelectionRange(pos, pos);
  } else {
    const lead = /\s$/.test(val) ? "" : " ";
    box.value = `${val}${lead}${token} `;
    box.focus();
    box.setSelectionRange(box.value.length, box.value.length);
  }
  fitMsg(box);
  if (isChat2) { closeChat2Palette(); resetHistoryNav("chat2"); syncChat2HasText(); keepChat2Draft(); }
  else { closeSlash(); resetHistoryNav("main"); syncHasText(); keepDraft(); }
  toast(`Inserted ${token}`);
  return true;
}
$("#msg")?.addEventListener("input", updateSlash);

// ---- Send ----
let touchSentAt = 0;
const sendBtn = $("#say button[type=submit]");
const isTouch = (ev) => ev.pointerType === "touch" || ev.pointerType === "pen";
sendBtn.addEventListener("pointerdown", (ev) => { if (isTouch(ev)) ev.preventDefault(); });
sendBtn.addEventListener("pointerup", (ev) => {
  if (!isTouch(ev)) return;
  ev.preventDefault();
  touchSentAt = Date.now();
  $("#msg").blur();
  submitMsg();
});
$("#say").onsubmit = (ev) => {
  ev.preventDefault();
  if (ev.submitter && Date.now() - touchSentAt < 800) return;
  submitMsg();
};
$("#stopbtn")?.addEventListener("click", () => {
  if (!chatView || chatView.socket?.readyState !== 1) return toast("Chat not connected yet");
  chatView.socket.send(JSON.stringify({ t: "abort" }));
});
const syncHasText = () => $("#say")?.classList.toggle("has-text", Boolean($("#msg")?.value.trim() || attachedItems.length));
$("#msg")?.addEventListener("input", syncHasText);
let stopDictation = () => {};
function submitMsg({ forceSendNow = null } = {}) {
  closeSlash();
  stopDictation(true);
  if (chatView && attachedItems.some((a) => a.fixed)) { toast("Wait for files to finish uploading"); return false; }
  const msg = $("#msg"), rawTyped = msg.value, typed = withAttached(rawTyped);
  if (chatView && !typed.trim()) return false;
  const target = attached;
  const btwMatch = chatView && /^\/btw(?:\s+([\s\S]*))?$/i.exec(typed.trim());
  if (btwMatch) {
    const q = (btwMatch[1] || "").trim();
    if (!q) {
      msg.value = ""; fitMsg(msg); syncHasText();
      resetHistoryNav("main");
      if (!reopenBtw(chatView)) toast("Usage: /btw <question>");
      return true;
    }
    if (isDraft(target)) { toast("Send a first message before using /btw"); return false; }
    if (!say(typed.trim())) { toast("Chat not connected yet"); return false; }
    recordSentMessage(target, rawTyped);
    resetHistoryNav("main");
    msg.value = ""; fitMsg(msg);
    attachedItems = [];
    if (draftFor) sessionAttaches.delete(draftFor);
    keepDraft();
    renderAttached();
    syncHasText();
    return true;
  }
  const text = chatView ? withMentions(withReader(typed), target) : withReader(typed);
  const sendNow = forceSendNow !== null ? forceSendNow : prefs.sendmode === "now";
  if (chatView && isDraft(target)) {
    const rawMsg = msg.value;
    recordSentMessage(target, rawMsg);
    resetHistoryNav("main");
    msg.value = ""; fitMsg(msg);
    attachedItems = [];
    if (draftFor) sessionAttaches.delete(draftFor);
    keepDraft();
    renderAttached();
    syncHasText();
    const restore = () => {
      if (attached === target && !msg.value) {
        msg.value = rawMsg; fitMsg(msg); syncHasText();
      }
    };
    const d = getDraft(target);
    if (d?.committing || typed.trim().startsWith("/")) {
      sendDraftCommand(target, text, { sendNow, onFail: restore });
    } else {
      materializeDraft(target, { text }).then((real) => { if (!real) restore(); });
    }
    return true;
  }
  if (!say(text, chatView ? { now: sendNow } : null)) { toast("Terminal not connected yet"); return false; }
  recordSentMessage(target, rawTyped);
  resetHistoryNav("main");
  if (chatView && sendNow && !typed.trim().startsWith("/")) setSendNowNext({ at: Date.now(), name: target });
  msg.value = ""; fitMsg(msg);
  attachedItems = [];
  if (draftFor) sessionAttaches.delete(draftFor);
  keepDraft();
  renderAttached();
  syncHasText();
  return true;
}

if (window.matchMedia("(pointer: coarse)").matches) {
  const msg = $("#msg");
  msg.setAttribute("inputmode", "none");
  msg.addEventListener("pointerdown", () => msg.removeAttribute("inputmode"));
  msg.addEventListener("blur", () => msg.setAttribute("inputmode", "none"));
}
function editInBox(text) {
  resetHistoryNav("main");
  const msg = $("#msg");
  msg.value = text;
  msg.oninput?.({ target: msg });
  msg.blur();
  msg.removeAttribute("inputmode");
  msg.focus();
  msg.setSelectionRange(msg.value.length, msg.value.length);
  syncHasText();
  updateSlash();
}
const Speech = window.SpeechRecognition || window.webkitSpeechRecognition;
$("#mic").title ||= "Dictate";
const Dictation = window.Capacitor?.Plugins?.Dictation;
const sepBase = (s) => s ? (/\s$/.test(s) ? s : `${s} `) : "";
let stopChat2Dictation = () => {};
const allDictationStoppers = [];
function stopOtherDictations(except) {
  for (const fn of allDictationStoppers) if (fn !== except) fn(true);
}
function bindDictation({ mic, msg, form, sendBtn: sBtn, getSession, onText }) {
  if (!mic || !msg) return () => {};
  mic.title ||= "Dictate";
  let stopper = () => {};
  if (Dictation) {
    let listening = false, base = "", done = "", targetSession = null;
    const put = (partial) => {
      if (getSession() !== targetSession) return;
      msg.value = base + [done, partial].filter(Boolean).join(" ");
      fitMsg(msg);
      onText();
    };
    const start = () => {
      targetSession = getSession();
      base = sepBase(msg.value); done = "";
      Dictation.start({ language: navigator.language || "en-US" }).catch((e) => { toast(`Mic: ${e.message}`); stop(); });
    };
    const stop = () => {
      if (!listening) return;
      listening = false; mic.classList.remove("on");
      Dictation.stop().catch(() => {});
    };
    stopper = stop;
    Dictation.addListener("partial", ({ text }) => { if (listening) put(text); });
    Dictation.addListener("segment", ({ text }) => {
      if (!listening || !text) return;
      done = [done, text].filter(Boolean).join(" ");
      put("");
    });
    Dictation.addListener("end", () => { if (listening) start(); });
    Dictation.addListener("error", ({ code, message }) => {
      if (!listening) return;
      if (code === 6 || code === 7) { start(); return; }
      toast(`Mic: ${message}`); stop();
    });
    mic.hidden = false;
    mic.onclick = () => {
      if (listening) { stop(); return; }
      stopOtherDictations(stopper);
      listening = true; mic.classList.add("on"); start();
    };
    form?.addEventListener("submit", () => stop());
    sBtn?.addEventListener("pointerup", () => stop());
  } else if (Speech || navigator.mediaDevices?.getUserMedia) {
    let rec = null, listening = false, media = null, keep = true, whisperSeq = 0;
    let sttWs = null, sttCtx = null, sttProc = null, sttGain = null, sttStream = null, sttFlushTimer = 0;
    const MIC_AUDIO = { audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true } };
    const sttModelQs = () => {
      const m = (prefs.stt_model || "").trim();
      return m && m !== "auto" ? `?model=${encodeURIComponent(m)}` : "";
    };
    const setMicBusy = (busy) => {
      mic.classList.toggle("busy", busy);
      mic.disabled = busy;
      mic.title = busy ? "Transcribing…" : "Dictate";
    };
    const closeStreamAudio = () => {
      try { sttProc?.disconnect(); } catch { /* ok */ }
      sttProc = null;
      try { sttGain?.disconnect(); } catch { /* ok */ }
      sttGain = null;
      try { sttCtx?.close(); } catch { /* ok */ }
      sttCtx = null;
      if (sttStream) { sttStream.getTracks().forEach((t) => t.stop()); sttStream = null; }
    };
    const downsample16k = (input, fromRate) => {
      const outRate = 16000;
      if (fromRate === outRate) {
        const pcm = new Int16Array(input.length);
        for (let i = 0; i < input.length; i++) pcm[i] = Math.max(-32768, Math.min(32767, Math.round(input[i] * 32767)));
        return pcm;
      }
      const ratio = fromRate / outRate, len = Math.max(1, Math.floor(input.length / ratio));
      const pcm = new Int16Array(len);
      for (let i = 0; i < len; i++) {
        const pos = i * ratio;
        const idx = Math.floor(pos);
        const frac = pos - idx;
        const s0 = input[idx] || 0;
        const s1 = input[Math.min(idx + 1, input.length - 1)] || 0;
        const s = s0 + (s1 - s0) * frac;
        pcm[i] = Math.max(-32768, Math.min(32767, Math.round(s * 32767)));
      }
      return pcm;
    };
    const streamRecord = async () => {
      const tok = ++whisperSeq, targetSession = getSession();
      let committed = sepBase(msg.value);
      let stream;
      try {
        stream = await navigator.mediaDevices.getUserMedia(MIC_AUDIO).catch(() => navigator.mediaDevices.getUserMedia({ audio: true }));
      } catch (e) { toast(`Mic: ${e.message}`); stop(); return; }
      if (!listening || tok !== whisperSeq || getSession() !== targetSession) { stream.getTracks().forEach((t) => t.stop()); return; }
      sttStream = stream;
      const proto = location.protocol === "https:" ? "wss" : "ws";
      const sock = new WebSocket(`${proto}://${location.host}/ws/transcribe${sttModelQs()}`);
      sttWs = sock;
      let opened = false;
      sock.onopen = () => {
        if (!listening || tok !== whisperSeq || getSession() !== targetSession) { sock.close(); closeStreamAudio(); return; }
        opened = true;
        const AC = window.AudioContext || window.webkitAudioContext;
        try { sttCtx = new AC({ sampleRate: 16000 }); } catch { sttCtx = new AC(); }
        if (sttCtx.state === "suspended") sttCtx.resume().catch(() => {});
        const src = sttCtx.createMediaStreamSource(stream);
        sttProc = sttCtx.createScriptProcessor(4096, 1, 1);
        sttGain = sttCtx.createGain();
        sttGain.gain.value = 0;
        sttProc.onaudioprocess = (ev) => {
          if (!listening || sock.readyState !== 1) return;
          const pcm = downsample16k(ev.inputBuffer.getChannelData(0), sttCtx.sampleRate);
          sock.send(pcm.buffer);
        };
        src.connect(sttProc);
        sttProc.connect(sttGain);
        sttGain.connect(sttCtx.destination);
      };
      sock.onmessage = (ev) => {
        if (tok !== whisperSeq || getSession() !== targetSession) return;
        let d;
        try { d = JSON.parse(ev.data); } catch { return; }
        if (d.error) { setMicBusy(false); toast(`STT: ${d.error}`); stop(); return; }
        if (d.status === "loading") { toast(`Loading voice model (${d.model || "STT"})…`); return; }
        const txt = (d.text || "").trim();
        if (!txt) return;
        msg.value = committed + txt;
        fitMsg(msg);
        onText();
        if (d.final) committed = sepBase(msg.value);
      };
      sock.onerror = () => {
        if (!opened && listening && tok === whisperSeq && getSession() === targetSession) {
          // Upstream doesn't support live WebSocket streaming (e.g. POST-only WhisperWriter): fall back cleanly.
          sttWs = null;
          closeStreamAudio();
          record();
        }
      };
      sock.onclose = () => {
        if (sttWs === sock) sttWs = null;
        if (tok === whisperSeq) {
          clearTimeout(sttFlushTimer);
          sttFlushTimer = 0;
          setMicBusy(false);
          if (listening) { listening = false; mic.classList.remove("on"); }
        }
        closeStreamAudio();
      };
    };
    const record = async () => {
      const tok = ++whisperSeq, targetSession = getSession();
      const base = sepBase(msg.value);
      let stream;
      try {
        stream = await navigator.mediaDevices.getUserMedia(MIC_AUDIO).catch(() => navigator.mediaDevices.getUserMedia({ audio: true }));
      } catch (e) { toast(`Mic: ${e.message}`); stop(); return; }
      if (!listening || tok !== whisperSeq || getSession() !== targetSession) { stream.getTracks().forEach((t) => t.stop()); return; }
      const chunks = [];
      media = new MediaRecorder(stream);
      media.ondataavailable = (ev) => chunks.push(ev.data);
      media.onstop = async () => {
        stream.getTracks().forEach((t) => t.stop());
        media = null;
        if (!keep || tok !== whisperSeq || getSession() !== targetSession) return;
        setMicBusy(true);
        try {
          const r = await fetch(`/api/transcribe${sttModelQs()}`, { method: "POST", headers: { "Content-Type": chunks[0]?.type || "audio/webm" }, body: new Blob(chunks) });
          const data = await r.json().catch(() => ({}));
          if (!r.ok) throw new Error(data.error || r.statusText);
          const text = (data.text || "").trim();
          if (text && tok === whisperSeq && getSession() === targetSession) {
            msg.value = sepBase(msg.value.startsWith(base) ? msg.value : base) + text;
            fitMsg(msg);
            onText();
          }
        } catch (e) { toast(`Voice: ${e.message}`); }
        finally { if (tok === whisperSeq) setMicBusy(false); }
      };
      media.start();
    };
    const stop = (send) => {
      listening = false; mic.classList.remove("on"); rec?.stop();
      keep = send !== true;
      if (!keep) { ++whisperSeq; setMicBusy(false); }
      if (media?.state === "recording") media.stop();
      if (sttWs) {
        const sock = sttWs;
        sttWs = null;
        closeStreamAudio();
        if (keep && sock.readyState === 1) {
          setMicBusy(true);
          try { sock.send(JSON.stringify({ t: "end" })); } catch { /* ok */ }
          clearTimeout(sttFlushTimer);
          sttFlushTimer = setTimeout(() => {
            try { sock.close(); } catch { /* ok */ }
            setMicBusy(false);
          }, 45000);
        } else {
          try { sock.close(); } catch { /* ok */ }
          setMicBusy(false);
        }
      } else {
        closeStreamAudio();
      }
    };
    stopper = stop;
    const listen = () => {
      const targetSession = getSession(), base = sepBase(msg.value);
      rec = new Speech();
      rec.lang = navigator.language || "en-US";
      rec.continuous = false;
      rec.interimResults = true;
      rec.onresult = (ev) => {
        if (!listening || getSession() !== targetSession) return;
        msg.value = base + ev.results[ev.results.length - 1][0].transcript.trim();
        fitMsg(msg);
        onText();
      };
      rec.onerror = (ev) => {
        if (ev.error === "no-speech" || ev.error === "aborted") return;
        toast(`Mic: ${ev.error}`); stop();
      };
      rec.onend = () => { rec = null; if (listening) listen(); };
      try { rec.start(); } catch (e) { toast(e.message); stop(); }
    };
    mic.hidden = false;
    mic.onclick = () => {
      if (listening) { stop(); return; }
      if (!prefs.transcribe && !Speech) { toast("Mic: no speech recognition in this browser"); return; }
      stopOtherDictations(stopper);
      listening = true; mic.classList.add("on");
      if (prefs.transcribe) streamRecord(); else listen();
    };
    form?.addEventListener("submit", () => stop(true));
    sBtn?.addEventListener("pointerup", () => stop(true));
  }
  allDictationStoppers.push(stopper);
  return stopper;
}
stopDictation = bindDictation({
  mic: $("#mic"), msg: $("#msg"), form: $("#say"), sendBtn,
  getSession: () => draftFor, onText: () => { onHistoryInput("main"); syncHasText(); keepDraft(); },
});
stopChat2Dictation = bindDictation({
  mic: $("#chat2mic"), msg: $("#chat2msg"), form: $("#chat2say"), sendBtn: $("#chat2say button[type=submit]"),
  getSession: () => chat2Name, onText: () => { onHistoryInput("chat2"); syncChat2HasText(); keepChat2Draft(); },
});
$("#msg").addEventListener("keydown", (ev) => {
  if (handlePaletteKey("main", ev)) return;
  if (handleHistoryKey("main", ev)) return;
  if (ev.key !== "Enter" || ev.shiftKey || ev.isComposing) return;
  if (chatView && (ev.ctrlKey || ev.metaKey)) {
    ev.preventDefault();
    if ($("#msg").value.trim() || attachedItems.length) {
      submitMsg({ forceSendNow: prefs.sendmode !== "now" });
    } else sendWaitingNow();
  } else if (window.matchMedia("(pointer: fine)").matches) {
    ev.preventDefault();
    submitMsg();
  }
});
function fitMsg(m) {
  if (!m.offsetHeight) return;
  m.style.height = "auto";
  const cs = getComputedStyle(m), pad = parseFloat(cs.paddingTop) + parseFloat(cs.paddingBottom);
  const max = (wide.matches ? 12 : 8) * parseFloat(cs.lineHeight) + pad;
  m.style.height = `${Math.min(m.scrollHeight, max)}px`;
  m.style.overflowY = m.scrollHeight > max ? "auto" : "hidden";
}
// ---- Up/Down arrow message history ----
const MSG_HISTORY_KEY = "deck-msg-history";
const MSG_HISTORY_MAX = 50;
const MSG_HISTORY_SESSIONS = 40;
const DECK_MENTION_NOTE_RE = /\n\n\[Deck: mentioned sessions: [^\n]+\]$/;
const DECK_READER_NOTE_RE = /\n\n\[Deck: the (?:reader|code editor) beside this chat has open: [^\n]+\]$/;
const ATTACHED_SPLIT = "\n\n---\nAttached:\n\n";
const ATTACHED_PREFIX = "---\nAttached:\n\n";
let msgHistory = {};
try { msgHistory = JSON.parse(localStorage.getItem(MSG_HISTORY_KEY) || "{}") || {}; } catch { /* none */ }
for (const [k, d] of Object.entries(msgHistory)) {
  if (!(d?.at > Date.now() - 30 * 86400e3) || !Array.isArray(d.items) || !d.items.length) delete msgHistory[k];
}
function saveMsgHistoryStore() {
  try {
    const keys = Object.keys(msgHistory);
    if (keys.length > MSG_HISTORY_SESSIONS) {
      keys.sort((a, b) => (msgHistory[a]?.at || 0) - (msgHistory[b]?.at || 0));
      for (const old of keys.slice(0, keys.length - MSG_HISTORY_SESSIONS)) delete msgHistory[old];
    }
    localStorage.setItem(MSG_HISTORY_KEY, JSON.stringify(msgHistory));
  } catch { /* private mode / quota */ }
}
function cleanHistoryText(text) {
  let s = String(text || "");
  s = s.replace(DECK_MENTION_NOTE_RE, "").replace(DECK_READER_NOTE_RE, "");
  if (s.startsWith(ATTACHED_PREFIX)) s = "";
  else {
    const cut = s.indexOf(ATTACHED_SPLIT);
    if (cut >= 0) s = s.slice(0, cut);
  }
  s = s.trim();
  if (!s || /^\[Request interrupted by user/.test(s)) return "";
  return s;
}
function recordSentMessage(name, text) {
  const clean = cleanHistoryText(text);
  if (!name || !clean) return;
  const entry = msgHistory[name] && Array.isArray(msgHistory[name].items)
    ? msgHistory[name]
    : (msgHistory[name] = { items: [], at: 0 });
  if (entry.items[entry.items.length - 1] !== clean) {
    entry.items.push(clean);
    if (entry.items.length > MSG_HISTORY_MAX) entry.items = entry.items.slice(-MSG_HISTORY_MAX);
  }
  entry.at = Date.now();
  saveMsgHistoryStore();
}
function mergeMsgHistory(chatList, localList) {
  const out = [];
  const push = (s) => {
    const t = cleanHistoryText(s);
    if (t && out[out.length - 1] !== t) out.push(t);
  };
  const c = (chatList || []).map(cleanHistoryText).filter(Boolean);
  const l = (localList || []).map(cleanHistoryText).filter(Boolean);
  let li = 0;
  for (let ci = 0; ci < c.length; ci++) {
    const msg = c[ci];
    const hit = l.indexOf(msg, li);
    if (hit >= 0) {
      for (let j = li; j < hit; j++) push(l[j]);
      push(msg);
      li = hit + 1;
    } else {
      push(msg);
    }
  }
  for (let j = li; j < l.length; j++) push(l[j]);
  return out;
}
function sessionMsgHistory(name, targetView) {
  return mergeMsgHistory(targetView?.userHistory, name ? msgHistory[name]?.items : null);
}
const historyNav = {
  main: { idx: -1, draft: "", list: [], pristine: false },
  chat2: { idx: -1, draft: "", list: [], pristine: false },
};
function resetHistoryNav(key = "main") {
  historyNav[key] = { idx: -1, draft: "", list: [], pristine: false };
}
function clearHistoryPristine(key = "main") {
  if (historyNav[key]) historyNav[key].pristine = false;
}
function onHistoryInput(key = "main") {
  const nav = historyNav[key];
  if (!nav || nav.idx < 0) return;
  const box = key === "chat2" ? $("#chat2msg") : $("#msg");
  nav.pristine = false;
  if (box) nav.list[nav.idx] = box.value;
}
function isSingleVisualLine(box) {
  const val = box.value || "";
  if (val.includes("\n")) return false;
  if (!val) return true;
  if (typeof getComputedStyle === "function" && box.offsetHeight) {
    const cs = getComputedStyle(box);
    const lh = parseFloat(cs.lineHeight) || parseFloat(cs.fontSize) * 1.4 || 20;
    const pad = (parseFloat(cs.paddingTop) || 0) + (parseFloat(cs.paddingBottom) || 0);
    if (box.scrollHeight > lh * 1.6 + pad) return false;
  }
  return true;
}
let historyMirror = null;
function getHistoryMirror() {
  if (historyMirror && historyMirror.isConnected) return historyMirror;
  if (typeof document === "undefined" || !document.body) return null;
  const el = document.createElement("div");
  el.setAttribute("aria-hidden", "true");
  el.style.cssText = "position:fixed;top:-9999px;left:-9999px;visibility:hidden;pointer-events:none;white-space:pre-wrap;overflow-wrap:break-word;word-wrap:break-word;";
  document.body.appendChild(el);
  historyMirror = el;
  return el;
}
function isAtBoundaryLine(box, dir) {
  const val = box.value || "";
  if (!val) return true;
  const pos = box.selectionStart ?? val.length;
  if (dir === "up" && pos === 0) return true;
  if (dir === "down" && pos === val.length) return true;
  if (isSingleVisualLine(box)) return true;
  if (dir === "up" && val.slice(0, pos).includes("\n")) return false;
  if (dir === "down" && val.slice(pos).includes("\n")) return false;
  if (typeof getComputedStyle === "function" && box.clientWidth) {
    const mirror = getHistoryMirror();
    if (mirror) {
      const cs = getComputedStyle(box);
      mirror.style.boxSizing = "border-box";
      mirror.style.width = `${box.clientWidth}px`;
      mirror.style.font = cs.font;
      mirror.style.fontFamily = cs.fontFamily;
      mirror.style.fontSize = cs.fontSize;
      mirror.style.fontWeight = cs.fontWeight;
      mirror.style.lineHeight = cs.lineHeight;
      mirror.style.letterSpacing = cs.letterSpacing;
      mirror.style.wordSpacing = cs.wordSpacing;
      mirror.style.tabSize = cs.tabSize;
      mirror.style.paddingTop = cs.paddingTop;
      mirror.style.paddingRight = cs.paddingRight;
      mirror.style.paddingBottom = cs.paddingBottom;
      mirror.style.paddingLeft = cs.paddingLeft;
      mirror.style.border = "0";
      const first = document.createElement("span");
      first.textContent = "\u200b";
      const caret = document.createElement("span");
      caret.textContent = "\u200b";
      const last = document.createElement("span");
      last.textContent = "\u200b";
      mirror.replaceChildren(
        first,
        document.createTextNode(val.slice(0, pos)),
        caret,
        document.createTextNode(val.slice(pos)),
        last,
      );
      const lh = parseFloat(cs.lineHeight) || parseFloat(cs.fontSize) * 1.4 || 20;
      const top = caret.offsetTop;
      if (dir === "up") return top - first.offsetTop < lh * 0.5;
      return last.offsetTop - top < lh * 0.5;
    }
  }
  return val.includes("\n");
}
function applyHistoryValue(key, text) {
  const isChat2 = key === "chat2";
  const box = isChat2 ? $("#chat2msg") : $("#msg");
  if (!box) return;
  closePalette(key);
  box.value = text;
  fitMsg(box);
  const pos = box.value.length;
  box.setSelectionRange?.(pos, pos);
  box.scrollTop = box.scrollHeight;
  if (isChat2) { syncChat2HasText(); keepChat2Draft(); }
  else { syncHasText(); keepDraft(); }
}
function handleHistoryKey(key, ev) {
  const nav = historyNav[key];
  if (!nav) return false;
  if (ev.key !== "ArrowUp" && ev.key !== "ArrowDown") {
    if (!["Shift", "Control", "Meta", "Alt"].includes(ev.key)) nav.pristine = false;
    return false;
  }
  if (ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.isComposing) {
    nav.pristine = false;
    return false;
  }
  const isChat2 = key === "chat2";
  const box = isChat2 ? $("#chat2msg") : $("#msg");
  const target = isChat2 ? chat2Name : attached;
  const targetView = isChat2 ? chat2View : chatView;
  if (!box || !target) return false;
  const val = box.value || "";
  const start = box.selectionStart ?? val.length;
  const end = box.selectionEnd ?? start;
  if (start !== end) { nav.pristine = false; return false; }
  if (ev.key === "ArrowUp") {
    if (!(nav.pristine || isAtBoundaryLine(box, "up"))) return false;
    if (nav.idx < 0) {
      const list = sessionMsgHistory(target, targetView);
      if (!list.length) return false;
      nav.draft = val;
      nav.list = list;
      nav.idx = list.length - 1;
    } else if (nav.idx > 0) {
      nav.idx--;
    } else {
      ev.preventDefault();
      return true;
    }
    ev.preventDefault();
    nav.pristine = true;
    applyHistoryValue(key, nav.list[nav.idx]);
    return true;
  }
  if (nav.idx < 0) return false;
  if (!(nav.pristine || isAtBoundaryLine(box, "down"))) return false;
  ev.preventDefault();
  if (nav.idx < nav.list.length - 1) {
    nav.idx++;
    nav.pristine = true;
    applyHistoryValue(key, nav.list[nav.idx]);
  } else {
    const draft = nav.draft;
    resetHistoryNav(key);
    applyHistoryValue(key, draft);
  }
  return true;
}
function handleChat2HistoryKey(ev) { return handleHistoryKey("chat2", ev); }

let drafts = {}, draftFor = null, draftTimer, chat2DraftFor = null, chat2DraftTimer;
try { drafts = JSON.parse(localStorage.getItem("deck-drafts") || "{}") || {}; } catch { /* none */ }
for (const [k, d] of Object.entries(drafts)) if (!(d?.at > Date.now() - 30 * 86400e3)) delete drafts[k];
function saveDraftsStore() {
  try { localStorage.setItem("deck-drafts", JSON.stringify(drafts)); } catch { /* this visit only */ }
}
function keepDraft() {
  clearTimeout(draftTimer);
  if (!draftFor) return;
  const v = $("#msg")?.value ?? "";
  if (v.trim()) drafts[draftFor] = { text: v, at: Date.now() }; else delete drafts[draftFor];
  saveDraftsStore();
}
function keepChat2Draft() {
  clearTimeout(chat2DraftTimer);
  if (!chat2DraftFor) return;
  const v = $("#chat2msg")?.value ?? "";
  if (v.trim()) drafts[chat2DraftFor] = { text: v, at: Date.now() }; else delete drafts[chat2DraftFor];
  saveDraftsStore();
}
function keepAllDrafts() { keepDraft(); keepChat2Draft(); }
const sessionAttaches = new Map();
let attachedItems = [];
const hasAnyAttachments = () => attachedItems.length > 0 || [...sessionAttaches.values()].some((a) => a.length > 0);
function migrateComposerKey(oldName, newName) {
  if (!oldName || !newName || oldName === newName) return;
  if (drafts[oldName]) {
    drafts[newName] = drafts[oldName];
    delete drafts[oldName];
    try { localStorage.setItem("deck-drafts", JSON.stringify(drafts)); } catch { /* this visit only */ }
  }
  if (sessionAttaches.has(oldName)) {
    sessionAttaches.set(newName, sessionAttaches.get(oldName));
    sessionAttaches.delete(oldName);
  }
  if (typeof msgHistory !== "undefined" && msgHistory[oldName]) {
    msgHistory[newName] = msgHistory[oldName];
    delete msgHistory[oldName];
    saveMsgHistoryStore();
  }
  if (draftFor === oldName) draftFor = newName;
  if (typeof chat2DraftFor !== "undefined" && chat2DraftFor === oldName) chat2DraftFor = newName;
  if (menuSession === oldName) setMenuSession(newName);
}
function useDraft(name) {
  if (name === draftFor) return;
  resetHistoryNav("main");
  stopDictation(true);
  keepDraft();
  if (draftFor) {
    if (attachedItems.length) sessionAttaches.set(draftFor, attachedItems);
    else sessionAttaches.delete(draftFor);
  }
  draftFor = name;
  attachedItems = (name && sessionAttaches.get(name)) || [];
  const msg = $("#msg");
  msg.value = (name && drafts[name]?.text) || "";
  fitMsg(msg);
  renderAttached();
  syncHasText();
}
function useChat2Draft(name) {
  if (name === chat2DraftFor) return;
  resetHistoryNav("chat2");
  stopChat2Dictation(true);
  keepChat2Draft();
  chat2DraftFor = name || null;
  const msg = $("#chat2msg");
  if (!msg) return;
  msg.value = (name && drafts[name]?.text) || "";
  fitMsg(msg);
  syncChat2HasText();
}
$("#msg").oninput = (ev) => { onHistoryInput("main"); fitMsg(ev.target); clearTimeout(draftTimer); draftTimer = setTimeout(keepDraft, 250); };
$("#msg").addEventListener("pointerdown", () => clearHistoryPristine("main"));
$("#msg").addEventListener("blur", keepDraft);
$("#chat2msg")?.addEventListener("input", () => { onHistoryInput("chat2"); clearTimeout(chat2DraftTimer); chat2DraftTimer = setTimeout(keepChat2Draft, 250); });
$("#chat2msg")?.addEventListener("pointerdown", () => clearHistoryPristine("chat2"));
$("#chat2msg")?.addEventListener("blur", keepChat2Draft);
addEventListener("pagehide", keepAllDrafts);
addEventListener("beforeunload", keepAllDrafts);
document.addEventListener("visibilitychange", () => { if (document.visibilityState === "hidden") keepAllDrafts(); });

const readerSent = new Map();
function withReader(text) {
  if (!chatView || !text.trim() || !attached) return text;
  const tabs = reviewOn && prefs.readernote !== false ? [...document.querySelectorAll("#doctabs .doctab")] : [];
  const code = codeOn && prefs.readernote !== false ? codeTabs.map((t) => `${t.host !== hostOf(attached || "") ? `${t.host}:` : ""}${t.root}/${t.path}${t.key === codeShown ? " (showing)" : ""}${t.dirty ? " (unsaved edits)" : ""}`) : [];
  const note = tabs.length ? `[Deck: the reader beside this chat has open: ${tabs.map((t) =>
    t.classList.contains("on") ? `${t.title} (showing)` : t.title).join(", ")}]`
    : code.length ? `[Deck: the code editor beside this chat has open: ${code.join(", ")}]` : "";
  if ((readerSent.get(attached) ?? "") === note) return text;
  readerSent.set(attached, note);
  return note ? `${text.trim()}\n\n${note}` : text;
}

const attachBox = $("#attach");
function attachFromShelf(id, targetName = attached) {
  const it = shelfLive.find((x) => x.id === id);
  if (!it) return;
  const isMain = !targetName || targetName === attached;
  const list = isMain ? attachedItems : (sessionAttaches.get(targetName) || []);
  if (!isMain && !sessionAttaches.has(targetName)) sessionAttaches.set(targetName, list);
  const add = it.kind === "folder" ? shelfLive.filter((x) => x.folder === id) : [it];
  for (const x of add) if (!list.some((a) => a.id === x.id)) {
    const a = { ...x, open: false };
    list.push(a);
    if (x.cut) fullItem(x).then((f) => { a.text = f.text; delete a.cut; });
  }
  if (isMain) { renderAttached(); syncHasText(); }
  else if (targetName === chat2Name) { renderChat2Attached(); syncChat2HasText(); }
}
async function uploadToChat(files, targetName = attached) {
  const isMain = !targetName || targetName === attached;
  let name = targetName;
  if (!name || (isMain ? !chatView : !chat2View)) return toast("Open a chat first");
  if (isDraft(name)) {
    const real = await materializeDraft(name, { text: "" });
    if (!real) return;
    name = real;
  }
  for (const f of files) {
    if (f.size > 30 * 1024 * 1024) { toast(`${f.name}: too big (30 MB at most)`); continue; }
    const row = { id: `up-${Date.now()}-${Math.random()}`, kind: "upload", open: false, title: `${f.name} (uploading…)`, text: "", fixed: true };
    const list = name === attached ? attachedItems : (sessionAttaches.get(name) || []);
    if (name !== attached) sessionAttaches.set(name, list);
    list.push(row);
    if (name === attached) { renderAttached(); syncHasText(); }
    else if (name === chat2Name) { renderChat2Attached(); syncChat2HasText(); }
    try {
      const out = await api("POST", `/api/sessions/${encodeURIComponent(name)}/upload?name=${encodeURIComponent(f.name)}`, f);
      Object.assign(row, { title: out.name, fixed: false,
        text: `Uploaded to ${out.host}: ${out.path} (${out.size >= 1048576 ? (out.size / 1048576).toFixed(1) + " MB" : Math.ceil(out.size / 1024) + " KB"})` });
    } catch (e) {
      const cur = name === attached ? attachedItems : (sessionAttaches.get(name) || []);
      const idx = cur.indexOf(row);
      if (idx >= 0) cur.splice(idx, 1);
      toast(`${f.name}: ${e.message || "upload failed"}`);
    }
    if (name === attached) { renderAttached(); syncHasText(); }
    else if (name === chat2Name) { renderChat2Attached(); syncChat2HasText(); }
  }
}
function pastedFiles(dt) {
  const files = [...(dt?.files || [])];
  const stamp = new Date().toISOString().slice(0, 19).replace(/[T:]/g, "-");
  return files.map((f, i) => /^image\.\w+$/.test(f.name) || !f.name
    ? new File([f], `pasted-${stamp}${files.length > 1 ? `-${i + 1}` : ""}.${(f.type.split("/")[1] || "png").replace("jpeg", "jpg")}`, { type: f.type })
    : f);
}
document.addEventListener("paste", (e) => {
  const files = pastedFiles(e.clipboardData);
  if (files.length && view === "term" && e.target.closest?.("#chat2pane") && chat2View && chat2Name && !e.target.closest?.("dialog")) {
    e.preventDefault();
    uploadToChat(files, chat2Name);
    return;
  }
  if (!files.length || !chatView || view !== "term" || e.target.closest?.("dialog, #shelf, #docpane, #codepane, #webpane")) return;
  e.preventDefault();
  uploadToChat(files);
});
$("#upbtn").onclick = (e) => openAttachPicker(e.currentTarget, paneCtx(false));
$("#upfile").onchange = (e) => { const files = [...e.target.files]; e.target.value = ""; uploadToChat(files); };
$("#chat2upbtn")?.addEventListener("click", (e) => openAttachPicker(e.currentTarget, paneCtx(true)));
$("#chat2upfile")?.addEventListener("change", (e) => { const files = [...e.target.files]; e.target.value = ""; uploadToChat(files, chat2Name); });
const hasFiles = (e) => e.dataTransfer?.types.includes("Files") && $("#term").classList.contains("chat");
$("#term").addEventListener("dragover", (e) => { if (hasFiles(e)) { e.preventDefault(); $("#term").classList.add("dropchat"); } });
$("#term").addEventListener("dragleave", (e) => { if (!e.currentTarget.contains(e.relatedTarget)) $("#term").classList.remove("dropchat"); });
$("#term").addEventListener("drop", (e) => {
  if (!hasFiles(e)) return;
  e.preventDefault();
  $("#term").classList.remove("dropchat");
  uploadToChat([...e.dataTransfer.files]);
});
const hasChat2Files = (e) => e.dataTransfer?.types.includes("Files") && Boolean(chat2View && chat2Name);
$("#chat2pane")?.addEventListener("dragover", (e) => { if (hasChat2Files(e)) { e.preventDefault(); $("#chat2pane").classList.add("dropchat"); } });
$("#chat2pane")?.addEventListener("dragleave", (e) => { if (!e.currentTarget.contains(e.relatedTarget)) $("#chat2pane").classList.remove("dropchat"); });
$("#chat2pane")?.addEventListener("drop", (e) => {
  if (!hasChat2Files(e)) return;
  e.preventDefault();
  $("#chat2pane").classList.remove("dropchat");
  uploadToChat([...e.dataTransfer.files], chat2Name);
});

function renderAttachList(box, items, redraw) {
  if (!box) return;
  box.hidden = !items.length;
  box.replaceChildren(...items.map((it, i) => {
    const body = h("div", { class: "cprose attbody" });
    if (it.open) body.innerHTML = chatMarkdown(it.text);
    return h("div", { class: `att${it.open ? " open" : ""}` },
      h("div", { class: "atthead" },
        h("button", { type: "button", class: "atttoggle", onclick: () => { it.open = !it.open; redraw(); } },
          h("span", { class: `shelfkind k-${it.kind}` }, { nl: "NL", doc: "Doc", quote: "Quote", link: "Link", upload: "File" }[it.kind] || "Turn"), " ",
          it.title || it.text.split("\n")[0].slice(0, 120)),
        it.fixed ? null : h("button", { type: "button", class: "attx", "aria-label": "Remove", onclick: () => { items.splice(i, 1); redraw(); } }, "×")),
      it.open ? body : null);
  }));
}
function renderAttached() { renderAttachList(attachBox, attachedItems, () => { renderAttached(); syncHasText(); }); }
function renderChat2Attached() {
  const items = chat2Name ? (sessionAttaches.get(chat2Name) || []) : [];
  renderAttachList($("#chat2attach"), items, () => { renderChat2Attached(); syncChat2HasText(); });
}
function withAttachedItems(text, items, target) {
  if (!items.length) return text;
  const parts = items.map((it, i) => it.kind === "doc" ? docPart(it, i, target)
    : it.kind === "link" ? `## ${i + 1}. Pinned page: ${it.title}\n\n${it.url}${it.text ? `\n\n${it.text}` : ""}`
    : it.kind === "upload" ? `## ${i + 1}. File: ${it.title}\n\n${it.text}`
    : it.kind === "quote" ? `## ${i + 1}. Highlighted in ${it.from}\n\n${it.text.split("\n").map((l) => `> ${l}`).join("\n")}`
    : `## ${i + 1}. ${it.title || "Saved " + (it.kind === "nl" ? "reply" : "turn")}\n\n${it.text}`);
  return `${text.trim()}\n\n---\nAttached:\n\n${parts.join("\n\n")}`.trim();
}
function withAttached(text) {
  if (!chatView) return text;
  return withAttachedItems(text, attachedItems, attached);
}
function withAttachedFor(name, text) {
  const items = name === attached ? attachedItems : (sessionAttaches.get(name) || []);
  return withAttachedItems(text, items, name);
}
function docPart(it, i, target = attached) {
  const head = `## ${i + 1}. Document: ${it.title || it.file?.name || "untitled"}`;
  if (it.file && target && hostOf(target) === it.file.host) {
    return it.file.linked
      ? `${head}\n\nThe file: ${it.file.path}`
      : `${head}\n\nThe file: ${it.file.path}\nIts text: ${it.file.path}.txt`;
  }
  const cut = 100000;
  return `${head}\n\n${it.text.slice(0, cut)}${it.text.length > cut ? "\n\n(cut here: the rest is on the shelf)" : ""}`;
}
function attachQuote(item) {
  attachedItems = attachedItems.filter((a) => a.kind !== "quote");
  attachedItems.push(item);
  renderAttached();
  syncHasText();
}

export {
  attachFromShelf, attachQuote, cleanHistoryText, closeChat2Palette, closeMenu, editInBox, fillMenu, fitMsg,
  handleChat2HistoryKey, handleChat2PaletteKey, hasAnyAttachments, insertSkillIntoChat, invalidateSlashSkills,
  keepChat2Draft, migrateComposerKey, preloadModels, recordSentMessage, renderAttached, renderChat2Attached,
  resetHistoryNav, sessionAttaches, stopChat2Dictation, updateChat2Palette, useChat2Draft, useDraft, withAttachedFor,
  withMentions,
};
