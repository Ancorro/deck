// ---- Web (PC): a web page beside the chat, in the reader's place ----
import { $, HOME_HOST, api, boardOn, chat2On, codeOn, confirmTwice, coreHooks, fit, h, hostBase, pluginsOn, reviewOn, setReviewOn, toast, view } from "./01-core.js";
import { screenOn, setBoard, setScreen, show, syncSplit } from "./02-prefs.js";
import { chatMarkdown } from "./08-markdown.js";
import { attachQuote } from "./09-composer.js";
import { DOCX, addDoc, downloadItem, fullItem, loadShelf, shelfLive, shelfOpen } from "./10-shelf.js";
import { setCode } from "./12-code.js";
import { setPlugins } from "./13-plugins.js";

let webOn = false, webUrl = "", webReq = 0, webFrame = null, pendingHostUrl = "";
const deckHost = typeof window.deckHost === "function" ? window.deckHost : null;
const isLocalWebUrl = (raw) => {
  try {
    const u = new URL(raw);
    if (u.origin === location.origin) return true;
    const host = (u.hostname || "").replace(/^\[|\]$/g, "").toLowerCase();
    if (!host || host === "localhost" || host === "127.0.0.1" || host === "::1") return true;
    if (host.endsWith(".localhost") || host.endsWith(".local") || host.endsWith(".internal") || host.endsWith(".ts.net")) return true;
    const m = /^(\d{1,3})\.(\d{1,3})\.\d{1,3}\.\d{1,3}$/.exec(host);
    if (m) {
      const a = +m[1], b = +m[2];
      if (a === 10 || a === 127 || (a === 192 && b === 168) || (a === 172 && b >= 16 && b <= 31) || (a === 100 && b >= 64 && b <= 127) || (a === 169 && b === 254)) return true;
    }
  } catch { /* invalid */ }
  return false;
};
function syncHost(url = "") {
  if (!deckHost) return;
  const r = $("#webbody").getBoundingClientRect(), d = devicePixelRatio;
  const covered = !webOn || !webUrl || r.width < 40 || r.height < 40
    || Boolean(document.querySelector("dialog[open], #tabmenu"));
  if (covered) {
    if (url) pendingHostUrl = url;
    deckHost(JSON.stringify({ t: "hide" })).catch(() => {});
    return;
  }
  const sendUrl = url || pendingHostUrl;
  pendingHostUrl = "";
  deckHost(JSON.stringify({ t: sendUrl ? "web" : "bounds", url: sendUrl,
    x: r.left * d, y: r.top * d, w: r.width * d, h: r.height * d })).catch(() => {});
}
if (deckHost) {
  let queued = 0;
  const later = () => { if (webOn && !queued) queued = requestAnimationFrame(() => { queued = 0; syncHost(); }); };
  new ResizeObserver(later).observe($("#webbody"));
  window.addEventListener("resize", later);
  const dlgObs = new MutationObserver(later);
  for (const d of document.querySelectorAll("dialog")) dlgObs.observe(d, { attributes: true, attributeFilter: ["open"] });
  new MutationObserver(later).observe(document.body, { childList: true });
}
function setWeb(on, { sync = true } = {}) {
  webOn = on;
  if (on && reviewOn) setReview(false);
  if (on && codeOn) setCode(false);
  if (on && pluginsOn) setPlugins(false);
  if (on && screenOn) { setScreen(false); window.deckScreen?.onShow("term"); }
  if (on && boardOn) setBoard(false);
  if (on && chat2On) coreHooks.setChat2?.(false);
  $("#webpane").hidden = !on;
  try { localStorage.setItem("deck-web", on ? webUrl || "1" : ""); } catch { /* fine */ }
  syncSplit();
  fit?.fit();
  if (sync || !on) syncHost();
}
function directWebFrame(url) {
  return h("iframe", { src: url, title: url, referrerpolicy: "no-referrer",
    sandbox: "allow-scripts allow-same-origin allow-forms allow-popups allow-popups-to-escape-sandbox allow-downloads allow-modals",
    allow: "clipboard-write; fullscreen" });
}
async function openWeb(url, { showTerm = true } = {}) {
  if (!/^https?:\/\//i.test(url)) url = `https://${url}`;
  try { new URL(url); } catch {
    webUrl = "";
    webFrame = null;
    $("#webbody").replaceChildren(h("p", { class: "hint" }, "Invalid address."));
    syncHost();
    return;
  }
  webUrl = url;
  $("#webaddr").value = url;
  $("#webout").href = url;
  if (!webOn || (showTerm && view !== "term")) { setWeb(true, { sync: false }); if (showTerm) show("term"); }
  else setWeb(true, { sync: false });
  const body = $("#webbody");
  if (deckHost) { webFrame = null; body.replaceChildren(); requestAnimationFrame(() => syncHost(url)); return; }
  if (isLocalWebUrl(url)) {
    webReq++;
    const frame = directWebFrame(url);
    webFrame = frame;
    body.replaceChildren(frame);
    return;
  }
  const seq = ++webReq;
  webFrame = null;
  body.replaceChildren(h("p", { class: "hint" }, "Loading…"));
  const probe = await api("GET", `/api/web/probe?url=${encodeURIComponent(url)}`).catch((e) => ({ frameable: false, error: e.message }));
  if (seq !== webReq || !webOn) return;
  const finalUrl = probe?.url || url;
  webUrl = finalUrl;
  $("#webaddr").value = finalUrl;
  $("#webout").href = finalUrl;
  try { localStorage.setItem("deck-web", webUrl || "1"); } catch { /* fine */ }
  if (probe?.frameable) {
    const frame = directWebFrame(finalUrl);
    webFrame = frame;
    body.replaceChildren(frame);
    return;
  }
  const frame = h("iframe", {
    src: `/api/web/proxy?url=${encodeURIComponent(finalUrl)}`,
    title: finalUrl,
    referrerpolicy: "no-referrer",
    sandbox: "allow-scripts allow-forms allow-popups allow-popups-to-escape-sandbox",
  });
  webFrame = frame;
  const notice = h("div", { class: "webnotice" },
    h("span", {}, "Proxied view (this site blocks direct framing)"),
    h("a", { href: finalUrl, target: "_blank", rel: "noopener noreferrer" }, "Open tab ↗"));
  body.replaceChildren(notice, frame);
}
window.addEventListener("message", (e) => {
  if (!webFrame || e.source !== webFrame.contentWindow) return;
  if (e.data?.type !== "deck-web-nav" || typeof e.data?.url !== "string") return;
  try {
    const u = new URL(e.data.url);
    if (u.protocol === "http:" || u.protocol === "https:") openWeb(u.href);
  } catch { /* ignore */ }
});
$("#webform").onsubmit = (e) => { e.preventDefault(); if ($("#webaddr").value.trim()) openWeb($("#webaddr").value.trim()); };
$("#docreload").onclick = () => { if (reviewDoc) openDoc(reviewDoc, true); };
$("#webreload").onclick = () => { if (webUrl) openWeb(webUrl); };
document.addEventListener("click", (e) => {
  const a = webOn && !e.ctrlKey && !e.metaKey && !e.shiftKey && e.button === 0 && e.target.closest?.("a[href]");
  if (!a || a.closest("#webpane, dialog") || a.hasAttribute("data-tab") || !/^https?:/i.test(a.href)) return;
  try { if (new URL(a.href).origin === location.origin) return; } catch { return; }
  e.preventDefault(); e.stopPropagation();
  openWeb(a.href);
}, true);
const openLink = (url) => webOn ? openWeb(url) : window.open(url, "_blank", "noopener");

// ---- Review (PC): read-only document view beside the chat ----
let reviewDoc = "", docBodyDoc = "", docRender = 0, docTabs = [], reviewCur = null, docEditing = false, docDirty = false;
try { docTabs = JSON.parse(localStorage.getItem("deck-review-tabs") || "[]"); } catch { /* none */ }
const docTitle = (it) => it.title || it.file?.name || (it.text || "").split("\n")[0].slice(0, 60) || "untitled";
function saveReview() {
  try {
    localStorage.setItem("deck-review", reviewOn ? reviewDoc || "1" : "");
    localStorage.setItem("deck-review-tabs", JSON.stringify(docTabs));
  } catch { /* fine */ }
}
function clearDocWatch() { clearInterval(linkWatch); linkWatch = 0; }
function setReviewPane(on) {
  setReviewOn(on);
  $("#docpane").hidden = !on;
  saveReview();
  if (on) { docTabsRender(); if (reviewCur) watchLinked(reviewCur); }
  else clearDocWatch();
}
function setReview(on) {
  if (on) {
    setPlugins(true, "shelf");
    return;
  }
  docEditing = false;
  docDirty = false;
  setReviewPane(false);
  syncSplit();
  fit?.fit();
}
function openSkillReview(path) {
  if (webOn) setWeb(false);
  if (codeOn) setCode(false);
  if (pluginsOn) setPlugins(false);
  if (screenOn) { setScreen(false); window.deckScreen?.onShow("term"); }
  if (boardOn) setBoard(false);
  if (chat2On) coreHooks.setChat2?.(false);
  setReviewPane(true);
  syncSplit();
  fit?.fit();
  show("term");
  return openDoc(`skill:${path}`, true);
}

// Skill files ("skill:<skill>/<path>") as read-only Review tabs.
const skillDocs = new Map();
const isSkillId = (id) => id.startsWith("skill:");
async function skillDoc(id, fresh = false) {
  if (!fresh && skillDocs.has(id)) return skillDocs.get(id);
  const path = id.slice(6);
  const label = path.startsWith("@notes/") ? path.slice(7) : path;
  const { text } = await api("GET", `/api/skills/file?path=${encodeURIComponent(path)}`);
  const it = Object.assign(skillDocs.get(id) || {}, { id, kind: "doc", skill: path, title: label, text,
    file: { name: label, type: /\.(md|markdown)$/i.test(label) ? "text/markdown" : "text/plain", host: HOME_HOST } });
  skillDocs.set(id, it);
  return it;
}
const docFileUrl = (it) => `${hostBase(it.file?.host)}/api/shelf/${it.id}/file`;

async function docTabsRender(fresh = true) {
  let fetched = null;
  if (fresh || !shelfLive.length) {
    fetched = await api("GET", "/api/shelf").catch(() => null);
    if (fetched === null) return null;
  }
  const items = (fetched || [...shelfLive]).filter((x) => !x.deleted && x.kind !== "folder");
  for (const id of docTabs) if (isSkillId(id)) { const sd = await skillDoc(id).catch(() => null); if (sd) items.push(sd); }
  docTabs = docTabs.filter((id) => items.some((x) => x?.id === id));
  if (!docTabs.includes(reviewDoc)) reviewDoc = docTabs.at(-1) || "";
  saveReview();
  $("#doctabs").replaceChildren(...docTabs.map((id) => {
    const it = items.find((x) => x?.id === id);
    return h("div", { class: `doctab${id === reviewDoc ? " on" : ""}`, title: docTitle(it) },
      h("button", { type: "button", class: "doctabname", onclick: (e) => {
        if (id !== reviewDoc && docEditing && docDirty) {
          if (!confirmTwice(e.currentTarget, "Discard?")) return;
          docDirty = false;
        }
        openDoc(id);
      } }, docTitle(it)),
      h("button", { type: "button", class: "doctabx", "aria-label": "Close", onclick: (e) => closeDoc(id, e.currentTarget) }, "×"));
  }));
  if (!reviewDoc) {
    docRender++;
    reviewCur = null;
    docBodyDoc = "";
    clearDocWatch();
    $("#docdl").hidden = true;
    $("#docreload").hidden = true;
    $("#docsrc").hidden = true;
    if ($("#docedit")) $("#docedit").hidden = true;
    if ($("#docsave")) $("#docsave").hidden = true;
    docEditing = false;
    docDirty = false;
    $("#docbody").replaceChildren(h("p", { class: "hint" }, "Drag something from the shelf here, or drop a PDF or text file."));
  }
  return items;
}
function closeDoc(id, btn = null) {
  if (reviewDoc === id && docEditing && docDirty && btn && !confirmTwice(btn, "Discard?")) return;
  docTabs = docTabs.filter((x) => x !== id);
  if (reviewDoc === id) {
    docEditing = false;
    docDirty = false;
    reviewDoc = docTabs.at(-1) || "";
    if (reviewDoc) return openDoc(reviewDoc);
    if (!pluginsOn && reviewOn) {
      saveReview();
      setReview(false);
      return;
    }
  }
  docTabsRender();
}

$("#docpane").addEventListener("dragover", (e) => { if (e.dataTransfer?.types.includes("Files")) { e.preventDefault(); $("#docpane").classList.add("dropchat"); } });
$("#docpane").addEventListener("dragleave", () => $("#docpane").classList.remove("dropchat"));
$("#docpane").addEventListener("drop", async (e) => {
  e.preventDefault();
  $("#docpane").classList.remove("dropchat");
  for (const f of e.dataTransfer?.files || []) {
    try { toast(`Reading ${f.name}…`); const it = await addDoc(f); await openDoc(it.id); }
    catch (err) { toast(err.message || `${f.name}: couldn't read it`); }
  }
  if (shelfOpen) loadShelf();
});

let docSource = false;
try { docSource = localStorage.getItem("deck-doc-source") === "1"; } catch { /* formatted */ }
const docSrcLabel = () => {
  $("#docsrc").textContent = docSource ? "Rendered" : "Source";
  $("#docsrc").title = docSource ? "Show this Markdown formatted" : "Show this Markdown's source text";
};
const frontMatterAsCode = (t) => t.replace(/^---\r?\n([\s\S]*?)\r?\n---(\r?\n|$)/, "```yaml\n$1\n```\n");

async function openDoc(id, fresh = false) {
  if (docEditing && docDirty && (fresh || id !== reviewDoc) && !confirmTwice($("#docreload"), "Discard?")) return;
  const mine = ++docRender;
  reviewDoc = id;
  if (id && !docTabs.includes(id)) docTabs.push(id);
  if (isSkillId(id)) await skillDoc(id, true).catch((e) => toast(e.message));
  if (mine !== docRender) return;
  const items = await docTabsRender(fresh);
  if (!items || mine !== docRender) return;
  const body = $("#docbody");
  const found = items.find((d) => d?.id === id);
  const it = found?.file?.type === "application/pdf" || found?.file?.type === DOCX ? found
    : found && !found.skill && (found.file?.linked || fresh) ? await api("GET", `${hostBase(found.file?.host)}/api/shelf/${id}`).catch(() => found) : await fullItem(found);
  if (!it || mine !== docRender) return;
  const switching = docBodyDoc !== id;
  docBodyDoc = id;
  reviewCur = it;
  docEditing = false;
  docDirty = false;
  watchLinked(it);
  const md = it.kind !== "doc" || /\.(md|markdown)$/i.test(it.title || "") || it.file?.type === "text/markdown";
  const editBtn = $("#docedit"), saveBtn = $("#docsave");
  const text = () => {
    docEditing = false;
    docDirty = false;
    $("#docsrc").hidden = !md;
    if (editBtn) { editBtn.hidden = !it.skill; editBtn.textContent = "Edit"; }
    if (saveBtn) { saveBtn.hidden = true; saveBtn.disabled = true; }
    body.replaceChildren(md && !docSource
      ? Object.assign(h("div", { class: "cprose" }), { innerHTML: chatMarkdown(frontMatterAsCode(it.text)) })
      : h("pre", { class: "doctext" }, it.text));
    if (switching) body.scrollTop = 0;
  };
  const enterEdit = () => {
    if (!it.skill) return;
    clearDocWatch();
    docEditing = true;
    docDirty = false;
    $("#docsrc").hidden = true;
    if (editBtn) { editBtn.hidden = false; editBtn.textContent = "Preview"; }
    const ta = h("textarea", { class: "doceditor", spellcheck: "false", "aria-label": `Edit ${docTitle(it)}` });
    ta.value = it.text || "";
    const save = async () => {
      if (!saveBtn || saveBtn.disabled) return;
      saveBtn.disabled = true;
      try {
        await api("PUT", "/api/skills/file", { path: it.skill, text: ta.value });
        it.text = ta.value;
        skillDocs.set(id, it);
        docDirty = false;
        toast("Saved");
      } catch (err) {
        saveBtn.disabled = false;
        toast(err.message || "Could not save skill file");
      }
    };
    if (saveBtn) {
      saveBtn.hidden = false;
      saveBtn.disabled = true;
      saveBtn.onclick = save;
    }
    ta.addEventListener("input", () => {
      docDirty = ta.value !== (it.text || "");
      if (saveBtn) saveBtn.disabled = !docDirty;
    });
    ta.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
        e.preventDefault();
        save();
      }
    });
    body.replaceChildren(ta);
    ta.focus();
  };
  if (editBtn) {
    editBtn.hidden = !it.skill;
    editBtn.textContent = "Edit";
    editBtn.onclick = () => {
      if (!docEditing) { enterEdit(); return; }
      if (docDirty && !confirmTwice(editBtn, "Discard?")) return;
      text();
      watchLinked(it);
    };
  }
  if (saveBtn) { saveBtn.hidden = true; saveBtn.disabled = true; }
  $("#docsrc").hidden = true;
  docSrcLabel();
  $("#docsrc").onclick = () => {
    docSource = !docSource;
    try { localStorage.setItem("deck-doc-source", docSource ? "1" : ""); } catch { /* fine */ }
    docSrcLabel();
    const keep = body.scrollHeight ? body.scrollTop / body.scrollHeight : 0;
    text();
    body.scrollTop = keep * body.scrollHeight;
  };
  body.style.setProperty("--doczoom", docZoom);
  $("#doczoomval").textContent = `${Math.round(docZoom * 100)}%`;
  $("#docreload").hidden = false;
  $("#docdl").hidden = it.kind !== "doc" || !!it.skill;
  $("#docdl").textContent = "Download";
  $("#docdl").onclick = (e) => downloadItem(it, e.currentTarget);
  if (it.file?.type === "application/pdf" || it.file?.type === DOCX) {
    body.replaceChildren(
      h("div", { class: "docbinary" },
        h("p", { class: "hint" }, `${docTitle(it)} (${it.file.type === "application/pdf" ? "PDF" : "Word document"})`),
        h("div", { class: "docbinary-acts" },
          h("a", { class: "ghost small", href: docFileUrl(it), target: "_blank", rel: "noopener noreferrer" }, "Open in browser tab"),
          h("button", { type: "button", class: "ghost small", onclick: (e) => downloadItem(it, e.currentTarget) }, "Download"))),
    );
    return;
  }
  return text();
}

let linkWatch = 0, linkBusy = false;
const docVersion = (it) => it.skill
  ? api("GET", `/api/skills/stat?path=${encodeURIComponent(it.skill)}`).then((m) => `${m.mtime}:${m.size}`)
  : api("GET", `${hostBase(it.file?.host)}/api/shelf/${it.id}/mtime`).then((m) => `${m.mtime}:${m.size}`);
function watchLinked(it) {
  clearDocWatch();
  if (!it.file?.linked && (it.kind !== "doc" || (it.file && !it.file.type.startsWith("text/")))) return;
  let seen = null;
  linkWatch = setInterval(async () => {
    if (reviewDoc !== it.id || !reviewOn || view !== "term") { clearDocWatch(); return; }
    if (document.hidden || linkBusy) return;
    linkBusy = true;
    try {
      const key = await docVersion(it).catch(() => null);
      if (key === null || reviewDoc !== it.id || !reviewOn || view !== "term") return;
      if (seen !== null && key !== seen) {
        const keep = $("#docbody").scrollTop;
        await openDoc(it.id, true);
        $("#docbody").scrollTop = keep;
      }
      seen = key;
    } finally { linkBusy = false; }
  }, 2000);
}

let docZoom = 1;
for (const [btn, by] of [["#doczoomout", -1], ["#doczoomin", 1]]) $(btn).onclick = () => {
  docZoom = Math.min(3, Math.max(0.5, Math.round((docZoom + by * 0.1) * 100) / 100));
  $("#doczoomval").textContent = `${Math.round(docZoom * 100)}%`;
  $("#docbody").style.setProperty("--doczoom", docZoom);
};
$("#docbody").addEventListener("pointerup", () => setTimeout(() => {
  if (docEditing) return;
  const sel = getSelection(), q = sel?.toString().trim();
  if (!q || q.length < 3 || !$("#docbody").contains(sel.anchorNode)) return;
  const doc = $("#doctabs .doctab.on")?.title || "the document";
  attachQuote({ id: "quote", kind: "quote", open: false, text: q,
    title: `${doc}: “${q.slice(0, 60)}${q.length > 60 ? "…" : ""}”`, from: doc });
}, 0));

export { docFileUrl, docTitle, openDoc, openLink, openSkillReview, openWeb, setReview, setReviewPane, setWeb, webOn };
coreHooks.docDirty = () => docEditing && docDirty;
