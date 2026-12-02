// ---- the message box and its tools: slash keys and menus, Harness, Move host, Send, dictation,
// drafts, and the shelf items attached to the next message ----
import {
  $, AGENT_TYPES, api, attached, chatView, codeOn, copyText, h, hostBase, hostOf, hostRow,
  menuReq, poll, prefs, renderList, reviewOn, sessions, setMenuReq, setMenuSession,
  toast, uiZoom, view, wide, ws,
} from "./01-core.js";
import { loadTabTrash } from "./05-tabs.js";
import { say } from "./06-terminal.js";
import { chatShell, sendWaitingNow, setSendNowNext } from "./07-chat.js";
import { chatMarkdown } from "./08-markdown.js";
import { fullItem, loadShelf, shelfLive } from "./10-shelf.js";
import { codeShown, codeTabs } from "./12-code.js";
import { hostList, loadHosts } from "./13-settings.js";

for (const k of document.querySelectorAll("#harness button[data-cmd], .msgbar button[data-cmd]")) k.onclick = () => {
  showHarness(false);
  if (k.closest(".msgbar") && chatShell) {
    if (menuReq?.btn === k) { closeMenu(); return; }
    if (k.dataset.cmd === "/model") { openModelPicker(k); return; }
    openMenu(k);
    return;
  }
  if (!say(k.dataset.cmd)) toast("Terminal not connected yet");
};
const providerCache = new Map();
async function openModelPicker(btn) {
  closeMenu();
  if (!attached) { toast("No session open"); return; }
  const rid = `mp${Date.now()}`, pop = $("#msgmenu");
  const cur = sessions.find((x) => x.name === attached);
  const curType = cur?.type || "";
  const at = hostBase(hostOf(attached));
  setMenuReq({ rid, btn }); setMenuSession(attached);
  btn.setAttribute("aria-expanded", "true");
  pop.classList.add("mmwide");
  pop.replaceChildren(h("div", { class: "mmnote" }, "Loading providers & models…"));
  pop.hidden = false;
  placeMenu();
  let providers = null;
  const cached = providerCache.get(at);
  if (cached && Date.now() - cached.at < 120e3) providers = cached.providers;
  else {
    try {
      const res = await api("GET", `${at}/api/models`);
      providers = Array.isArray(res?.providers) ? res.providers : [];
      providerCache.set(at, { at: Date.now(), providers });
    } catch {
      providers = null;
    }
  }
  if (menuReq?.rid !== rid) return;
  if (!providers || !providers.length) {
    pop.classList.remove("mmwide");
    return openMenu(btn);
  }
  let activeProv = "all", query = "";
  const search = h("input", { class: "mmsearch", type: "search", placeholder: "Filter providers or models…", autocomplete: "off" });
  const tabs = h("div", { class: "mmtabs" });
  const list = h("div", { class: "mmlist" });
  const pickModel = async (prov, modelId) => {
    closeMenu();
    if (prov.id === curType) {
      if (modelId) {
        if (!say(`/model ${modelId}`)) toast("Chat not connected yet");
      } else {
        openMenu(btn);
      }
      return;
    }
    try {
      toast(`Switching to ${prov.name}${modelId ? ` (${modelId})` : ""}…`);
      await api("POST", `/api/sessions/${encodeURIComponent(attached)}/swap`, { agent: prov.id, model: modelId || "" });
      poll();
    } catch (err) {
      toast(err.message || "Could not switch agent");
    }
  };
  const render = () => {
    const q = query.trim().toLowerCase();
    tabs.replaceChildren(
      h("button", { type: "button", class: `mmtab${activeProv === "all" ? " on" : ""}`, onclick: () => { activeProv = "all"; render(); } }, "All"),
      ...providers.map((p) => h("button", {
        type: "button",
        class: `mmtab${activeProv === p.id ? " on" : ""}${p.id === curType ? " cur" : ""}`,
        onclick: () => { activeProv = p.id; render(); },
      }, `${p.glyph || ""} ${p.name}`.trim())),
    );
    const rows = [];
    for (const p of providers) {
      if (activeProv !== "all" && activeProv !== p.id) continue;
      const models = (p.models && p.models.length) ? p.models : [{ model: "", displayName: "Default" }];
      const matched = q ? models.filter((m) =>
        `${p.name} ${p.id} ${m.displayName || ""} ${m.model || ""}`.toLowerCase().includes(q)) : models;
      if (!matched.length) continue;
      rows.push(h("div", { class: "mmgroup" },
        h("span", {}, `${p.glyph || ""} ${p.name}`.trim()),
        p.id === curType ? h("span", { class: "mmbadge" }, "current") : ""));
      for (const m of matched) {
        const label = m.displayName || m.model || "Default";
        const sub = m.model && m.model !== label ? m.model : "";
        rows.push(h("button", { type: "button", class: "mmitem", onclick: () => pickModel(p, m.model || "") },
          h("span", { class: "mmitemname" }, label),
          sub ? h("span", { class: "mmitemsub" }, sub) : ""));
      }
    }
    list.replaceChildren(...(rows.length ? rows : [h("div", { class: "mmnote" }, "No matching models")]));
    placeMenu();
  };
  search.oninput = () => { query = search.value; render(); };
  pop.replaceChildren(search, tabs, list);
  render();
  search.focus();
}
async function openAttachPicker(btn) {
  if (menuReq?.btn === btn) { closeMenu(); return; }
  closeMenu();
  const rid = `ap${Date.now()}`, pop = $("#msgmenu");
  setMenuReq({ rid, btn }); setMenuSession(attached);
  btn.setAttribute("aria-expanded", "true");
  pop.classList.add("mmwide");
  pop.hidden = false;
  if (!shelfLive.length) await loadShelf();
  if (menuReq?.rid !== rid) return;
  const items = shelfLive.filter((x) => !x.deleted && x.kind !== "folder");
  let query = "";
  const uploadBtn = h("button", { type: "button", class: "mmitem mmaction", onclick: () => { closeMenu(); $("#upfile").click(); } },
    h("span", { class: "mmitemname" }, "Upload files from device…"));
  const search = items.length > 4
    ? h("input", { class: "mmsearch", type: "search", placeholder: "Filter shelf items…", autocomplete: "off" })
    : null;
  const list = h("div", { class: "mmlist" });
  const kindIcon = (it) => it.kind === "doc" ? "📄" : it.kind === "link" ? "🔗" : "💬";
  const render = () => {
    const q = query.trim().toLowerCase();
    const matched = q ? items.filter((it) => `${it.title || ""} ${it.file?.name || ""} ${it.url || ""}`.toLowerCase().includes(q)) : items;
    const rows = [h("div", { class: "mmgroup" }, h("span", {}, "From Shelf"))];
    if (!matched.length) {
      rows.push(h("div", { class: "mmnote" }, items.length ? "No matching shelf items" : "Shelf is empty"));
    } else {
      for (const it of matched.slice(0, 40)) {
        const added = attachedItems.some((a) => a.id === it.id);
        const title = it.title || it.file?.name || (it.text || "").split("\n")[0].slice(0, 60) || "untitled";
        rows.push(h("button", {
          type: "button",
          class: `mmitem${added ? " added" : ""}`,
          onclick: () => { attachFromShelf(it.id); render(); toast(`Attached: ${title}`); },
        }, h("span", { class: "mmitemname" }, `${kindIcon(it)} ${title}`), added ? h("span", { class: "mmbadge" }, "added") : ""));
      }
    }
    list.replaceChildren(...rows);
    placeMenu();
  };
  if (search) search.oninput = () => { query = search.value; render(); };
  pop.replaceChildren(uploadBtn, ...(search ? [search] : []), list);
  render();
  if (search) search.focus();
}
function openMenu(btn) {
  closeMenu();
  if (ws?.readyState !== 1) { toast("Chat not connected yet"); return; }
  const rid = `m${Date.now()}`, pop = $("#msgmenu");
  setMenuReq({ rid, btn }); setMenuSession(attached);
  btn.setAttribute("aria-expanded", "true");
  pop.replaceChildren(h("div", { class: "mmnote" }, "…"));
  pop.hidden = false;
  placeMenu();
  ws.send(JSON.stringify({ t: "menu", text: btn.dataset.cmd, rid }));
  setTimeout(() => {
    if (menuReq?.rid === rid && !menuReq.answered && !pop.querySelector("button")) {
      pop.replaceChildren(h("div", { class: "mmnote" }, "No answer: Harness → Restart gives this chat the menus"));
      placeMenu();
    }
  }, 30000);
}
function fillMenu(ev) {
  if (menuReq) menuReq.answered = true;
  const pop = $("#msgmenu");
  pop.replaceChildren(...(ev.options?.length ? [
    ...(ev.title ? [h("div", { class: "mmtitle" }, ev.title)] : []),
    ...ev.options.map((o) => h("button", { type: "button", onclick: () => {
      if (ws?.readyState !== 1) return toast("Chat not connected yet");
      ws.send(JSON.stringify({ t: "answer", id: ev.id, value: o }));
      closeMenu();
    } }, o.trim()))] : [h("div", { class: "mmnote" }, ev.message || "Nothing to choose from")]));
  placeMenu();
}
function placeMenu() {
  const { btn } = menuReq || {}, pop = $("#msgmenu"), box = pop.parentElement;
  if (!btn) return;
  const b = btn.getBoundingClientRect(), o = box.getBoundingClientRect();
  const right = !!btn.closest(".mbr") && wide.matches, l = (b.left - o.left) / uiZoom(), r = (o.right - b.right) / uiZoom();
  pop.style.left = right ? "auto" : `${l}px`;
  pop.style.right = right ? `${Math.max(0, r)}px` : "auto";
  const over = (pop.getBoundingClientRect().right - o.right) / uiZoom();
  if (!right && over > 0) pop.style.left = `${Math.max(0, l - over)}px`;
}
function closeMenu() {
  const pop = $("#msgmenu");
  pop.hidden = true;
  pop.classList.remove("mmwide");
  menuReq?.btn.setAttribute("aria-expanded", "false");
  setMenuReq(null);
}
function showHarness(on) {
  const cur = sessions.find((x) => x.name === attached);
  const isAgy = cur?.type === "agy";
  const isOrch = isAgy && !!chatView?.orchestrator;
  for (const b of document.querySelectorAll("#harness .chatonly")) {
    b.hidden = !chatView
      || (b.classList.contains("agyonly") && !isAgy)
      || (b.classList.contains("orchonly") && !isOrch)
      || (b.classList.contains("noorch") && isOrch);
  }
  $("#sampling").hidden = cur?.type !== "opencode";
  $("#harness").hidden = !on;
  $("#harnessbtn").setAttribute("aria-expanded", on);
}
$("#harnessbtn").onclick = () => showHarness($("#harness").hidden);
$("#sampling").onclick = async () => {
  showHarness(false);
  const at = hostBase(hostOf(attached)), f = $("#sampform").elements;
  $("#samperr").textContent = "";
  $("#samphost").textContent = hostOf(attached);
  try {
    const { sampling = {} } = await api("GET", `${at}/api/settings`);
    for (const a of ["plan", "build"]) for (const k of ["temperature", "top_p", "top_k"]) f[`${a}-${k}`].value = sampling[a]?.[k] ?? "";
  } catch (err) { toast(err.message); return; }
  $("#sampdlg").dataset.at = at;
  $("#sampdlg").showModal();
};
$("#sampform").addEventListener("change", async (e) => {
  const [agent, k] = e.target.name.split("-");
  $("#samperr").textContent = "";
  try {
    await api("PUT", `${$("#sampdlg").dataset.at}/api/settings`, { sampling: { [agent]: { [k]: e.target.value.trim() } } });
  } catch (err) { $("#samperr").textContent = err.message; }
});
$("#sampform").onsubmit = (e) => { e.preventDefault(); document.activeElement?.blur(); };
$("#sampclose").onclick = () => $("#sampdlg").close();
$("#projectbtn").onclick = () => {
  showHarness(false);
  if (!attached) return;
  const known = new Set([...sessions.map((s) => s.project), ...shelfLive.filter((x) => x.main).map((x) => x.project)].filter(Boolean));
  $("#projlist").replaceChildren(...[...known].sort().map((p) => h("option", { value: p })));
  $("#projform").elements.project.value = sessions.find((x) => x.name === attached)?.project || "";
  $("#projerr").textContent = "";
  $("#projdlg").dataset.name = attached;
  $("#projdlg").showModal();
};
async function saveProject(value) {
  const v = value.trim(), body = /^([~/]|[A-Za-z]:[\\/])/.test(v) ? { folder: v } : { project: v };
  try {
    await api("PUT", `/api/sessions/${encodeURIComponent($("#projdlg").dataset.name)}/project`, body);
  } catch (err) { $("#projerr").textContent = err.message; return; }
  $("#projdlg").close();
  poll();
}
$("#projform").onsubmit = (e) => { e.preventDefault(); saveProject(e.target.elements.project.value); };
$("#projreset").onclick = () => saveProject("");
$("#projclose").onclick = () => $("#projdlg").close();

// ---- Harness actions ----
$("#restartagent").onclick = async () => {
  showHarness(false);
  if (!attached) return toast("No session open");
  try { await api("POST", `/api/sessions/${encodeURIComponent(attached)}/restart`); toast("Restarting…"); }
  catch (e) { toast(e.message); }
};
$("#copytext").onclick = async () => {
  showHarness(false);
  if (!attached) return toast("No session open");
  try {
    const { text } = await api("GET", `/api/sessions/${encodeURIComponent(attached)}/text`);
    const body = $("#copybody");
    body.value = text;
    $("#copy").showModal();
    body.scrollTop = body.scrollHeight;
  } catch (e) { toast(e.message); }
};
$("#movesess").onclick = async () => {
  showHarness(false);
  const s = sessions.find((x) => x.name === attached);
  if (!s || !s.chat || !AGENT_TYPES.includes(s.type) || s.type === "agy") return toast("Move host works in agent chats (except Gemini)");
  await loadHosts();
  const others = hostList.filter((x) => x.name !== s.host);
  renderList($("#movelist"), others.map((x) => hostRow({ title: x.name, sub: x.aka || null, onclick: () => moveTo(x.name) })), "No other hosts.");
  $("#movehost").showModal();
};
async function moveTo(host) {
  const name = attached;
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
  if (menuReq && !ev.target.closest("#msgmenu, .msgbar button[data-cmd], #upbtn")) closeMenu();
});
document.addEventListener("keydown", (ev) => { if (ev.key === "Escape" && menuReq) closeMenu(); });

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
  stopDictation(true);
  if (chatView && attachedItems.some((a) => a.fixed)) { toast("Wait for files to finish uploading"); return false; }
  const msg = $("#msg"), typed = withAttached(msg.value);
  if (chatView && !typed.trim()) return false;
  const target = attached;
  const text = withReader(typed);
  if (!say(text)) { toast("Terminal not connected yet"); return false; }
  const sendNow = forceSendNow !== null ? forceSendNow : prefs.sendmode === "now";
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
  const msg = $("#msg");
  msg.value = text;
  msg.oninput?.({ target: msg });
  msg.blur();
  msg.removeAttribute("inputmode");
  msg.focus();
  msg.setSelectionRange(msg.value.length, msg.value.length);
}
const Speech = window.SpeechRecognition || window.webkitSpeechRecognition;
const Dictation = window.Capacitor?.Plugins?.Dictation;
const sepBase = (s) => s ? (/\s$/.test(s) ? s : `${s} `) : "";
if (Dictation) {
  const mic = $("#mic"), msg = $("#msg");
  let listening = false, base = "", done = "", targetSession = null;
  const put = (partial) => {
    if (draftFor !== targetSession) return;
    msg.value = base + [done, partial].filter(Boolean).join(" ");
    fitMsg(msg);
  };
  const start = () => {
    targetSession = draftFor;
    base = sepBase(msg.value); done = "";
    Dictation.start({ language: navigator.language || "en-US" }).catch((e) => { toast(`Mic: ${e.message}`); stop(); });
  };
  const stop = () => {
    if (!listening) return;
    listening = false; mic.classList.remove("on");
    Dictation.stop().catch(() => {});
  };
  stopDictation = stop;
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
    listening = true; mic.classList.add("on"); start();
  };
  $("#say").addEventListener("submit", stop);
  sendBtn.addEventListener("pointerup", stop);
} else if (Speech || navigator.mediaDevices?.getUserMedia) {
  const mic = $("#mic"), msg = $("#msg");
  let rec = null, listening = false, media = null, keep = true, whisperSeq = 0;
  const record = async () => {
    const tok = ++whisperSeq, targetSession = draftFor;
    const base = sepBase(msg.value);
    let stream;
    try { stream = await navigator.mediaDevices.getUserMedia({ audio: true }); } catch (e) { toast(`Mic: ${e.message}`); stop(); return; }
    if (!listening || tok !== whisperSeq || draftFor !== targetSession) { stream.getTracks().forEach((t) => t.stop()); return; }
    const chunks = [];
    media = new MediaRecorder(stream);
    media.ondataavailable = (ev) => chunks.push(ev.data);
    media.onstop = async () => {
      stream.getTracks().forEach((t) => t.stop());
      media = null;
      if (!keep || tok !== whisperSeq || draftFor !== targetSession) return;
      mic.disabled = true;
      try {
        const r = await fetch("/api/transcribe", { method: "POST", headers: { "Content-Type": chunks[0]?.type || "audio/webm" }, body: new Blob(chunks) });
        const data = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(data.error || r.statusText);
        const text = (data.text || "").trim();
        if (text && tok === whisperSeq && draftFor === targetSession) {
          msg.value = sepBase(msg.value.startsWith(base) ? msg.value : base) + text;
          fitMsg(msg);
        }
      } catch (e) { toast(`Whisper: ${e.message}`); }
      finally { if (tok === whisperSeq) mic.disabled = false; }
    };
    media.start();
  };
  const stop = (send) => {
    listening = false; mic.classList.remove("on"); rec?.stop();
    keep = send !== true;
    if (!keep) ++whisperSeq;
    if (media?.state === "recording") media.stop();
  };
  stopDictation = stop;
  const listen = () => {
    const targetSession = draftFor, base = sepBase(msg.value);
    rec = new Speech();
    rec.lang = navigator.language || "en-US";
    rec.continuous = false;
    rec.interimResults = true;
    rec.onresult = (ev) => {
      if (!listening || draftFor !== targetSession) return;
      msg.value = base + ev.results[ev.results.length - 1][0].transcript.trim();
      fitMsg(msg);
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
    listening = true; mic.classList.add("on");
    if (prefs.transcribe) record(); else listen();
  };
  $("#say").addEventListener("submit", () => stop(true));
  sendBtn.addEventListener("pointerup", () => stop(true));
}
$("#msg").addEventListener("keydown", (ev) => {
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
let drafts = {}, draftFor = null, draftTimer;
try { drafts = JSON.parse(localStorage.getItem("deck-drafts") || "{}") || {}; } catch { /* none */ }
for (const [k, d] of Object.entries(drafts)) if (!(d?.at > Date.now() - 30 * 86400e3)) delete drafts[k];
function keepDraft() {
  clearTimeout(draftTimer);
  if (!draftFor) return;
  const v = $("#msg").value;
  if (v.trim()) drafts[draftFor] = { text: v, at: Date.now() }; else delete drafts[draftFor];
  try { localStorage.setItem("deck-drafts", JSON.stringify(drafts)); } catch { /* this visit only */ }
}
const sessionAttaches = new Map();
let attachedItems = [];
const hasAnyAttachments = () => attachedItems.length > 0 || [...sessionAttaches.values()].some((a) => a.length > 0);
function useDraft(name) {
  if (name === draftFor) return;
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
}
$("#msg").oninput = (ev) => { fitMsg(ev.target); clearTimeout(draftTimer); draftTimer = setTimeout(keepDraft, 400); };
addEventListener("pagehide", keepDraft);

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
function attachFromShelf(id) {
  const it = shelfLive.find((x) => x.id === id);
  if (!it) return;
  const add = it.kind === "folder" ? shelfLive.filter((x) => x.folder === id) : [it];
  for (const x of add) if (!attachedItems.some((a) => a.id === x.id)) {
    const a = { ...x, open: false };
    attachedItems.push(a);
    if (x.cut) fullItem(x).then((f) => { a.text = f.text; delete a.cut; });
  }
  renderAttached();
}
async function uploadToChat(files) {
  const name = attached;
  if (!name || !chatView) return toast("Open a chat first");
  for (const f of files) {
    if (f.size > 30 * 1024 * 1024) { toast(`${f.name}: too big (30 MB at most)`); continue; }
    const row = { id: `up-${Date.now()}-${Math.random()}`, kind: "upload", open: false, title: `${f.name} (uploading…)`, text: "", fixed: true };
    const list = name === attached ? attachedItems : (sessionAttaches.get(name) || []);
    if (name !== attached) sessionAttaches.set(name, list);
    list.push(row);
    if (name === attached) renderAttached();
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
    if (name === attached) renderAttached();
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
  if (!files.length || !chatView || view !== "term" || e.target.closest?.("dialog, #shelf, #docpane, #codepane, #webpane")) return;
  e.preventDefault();
  uploadToChat(files);
});
$("#upbtn").onclick = (e) => openAttachPicker(e.currentTarget);
$("#upfile").onchange = (e) => { const files = [...e.target.files]; e.target.value = ""; uploadToChat(files); };
const hasFiles = (e) => e.dataTransfer?.types.includes("Files") && $("#term").classList.contains("chat");
$("#term").addEventListener("dragover", (e) => { if (hasFiles(e)) { e.preventDefault(); $("#term").classList.add("dropchat"); } });
$("#term").addEventListener("dragleave", (e) => { if (!e.currentTarget.contains(e.relatedTarget)) $("#term").classList.remove("dropchat"); });
$("#term").addEventListener("drop", (e) => {
  if (!hasFiles(e)) return;
  e.preventDefault();
  $("#term").classList.remove("dropchat");
  uploadToChat([...e.dataTransfer.files]);
});

function renderAttached() {
  attachBox.hidden = !attachedItems.length;
  attachBox.replaceChildren(...attachedItems.map((it, i) => {
    const body = h("div", { class: "cprose attbody" });
    if (it.open) body.innerHTML = chatMarkdown(it.text);
    return h("div", { class: `att${it.open ? " open" : ""}` },
      h("div", { class: "atthead" },
        h("button", { type: "button", class: "atttoggle", onclick: () => { it.open = !it.open; renderAttached(); } },
          h("span", { class: `shelfkind k-${it.kind}` }, { nl: "NL", doc: "Doc", quote: "Quote", link: "Link", upload: "File" }[it.kind] || "Turn"), " ",
          it.title || it.text.split("\n")[0].slice(0, 120)),
        it.fixed ? null : h("button", { type: "button", class: "attx", "aria-label": "Remove", onclick: () => { attachedItems.splice(i, 1); renderAttached(); } }, "×")),
      it.open ? body : null);
  }));
}
function withAttached(text) {
  if (!chatView) return text;
  const items = attachedItems;
  if (!items.length) return text;
  const parts = items.map((it, i) => it.kind === "doc" ? docPart(it, i)
    : it.kind === "link" ? `## ${i + 1}. Pinned page: ${it.title}\n\n${it.url}${it.text ? `\n\n${it.text}` : ""}`
    : it.kind === "upload" ? `## ${i + 1}. File: ${it.title}\n\n${it.text}`
    : it.kind === "quote" ? `## ${i + 1}. Highlighted in ${it.from}\n\n${it.text.split("\n").map((l) => `> ${l}`).join("\n")}`
    : `## ${i + 1}. ${it.title || "Saved " + (it.kind === "nl" ? "reply" : "turn")}\n\n${it.text}`);
  return `${text.trim()}\n\n---\nAttached:\n\n${parts.join("\n\n")}`.trim();
}
function docPart(it, i) {
  const head = `## ${i + 1}. Document: ${it.title || it.file?.name || "untitled"}`;
  if (it.file && attached && hostOf(attached) === it.file.host) {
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
}

export { attachFromShelf, attachQuote, closeMenu, editInBox, fillMenu, fitMsg, hasAnyAttachments, renderAttached, sessionAttaches, useDraft };
