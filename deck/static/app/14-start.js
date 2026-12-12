// @ts-check
// ---- start: what runs once the whole script is in ----
import {
  $, api, clock, closeSocket, connectLive, copyText, dropLive, errText, fmtSize, fullName, HOME_HOST, hostBase, hostOf,
  h, liveOn, onEvent, poll, S, toast, wide,
} from "./01-core.js";
import { applyPrefs, computerScreen, loadPrefs, loadSavedPane, sessionKey, setPane, show } from "./02-prefs.js";
import "./03-pairing.js";
import { loadButtons, renderPad } from "./04-pad.js";
import { renderChips } from "./05-tabs.js";
import { detach, restoreTerminal } from "./06-terminal.js";
import { chatCache, chatShell, connectChat, noteChats, pruneChatCopies, sidePane, syncChat2Picker } from "./07-chat.js";
import { preloadModels, useDraft } from "./09-composer.js";
import { loadBoard, loadShelf, renderProjBar, saveFile, shelfOpen } from "./10-shelf.js";
import { codeFollow, openCodeFile } from "./12-code.js";
import { loadHosts, renderLogins, saveSetting } from "./13-settings.js";
import { loadPlugins } from "./13-plugins.js";

/** @type {string | null} */
let boardSeq = null;
let wantChat2 = false;
onEvent("sync", () => {
  void loadPrefs(); void loadButtons(); void loadHosts();
  if (shelfOpen || chatShell) void loadShelf();
});
onEvent("sessions", ({ rev }) => {
  void pruneChatCopies();
  noteChats(S.sessions);
  renderProjBar();
  syncChat2Picker();
  if (wantChat2 && wide.matches && S.pane.k !== "chat2" && S.sessions.some((s) => s.chat && !s.draft)) {
    wantChat2 = false;
    setPane({ k: "chat2" });
  }
  const changed = rev !== boardSeq;
  boardSeq = rev;
  void loadBoard(changed);
});
onEvent("render", () => {
  renderPad();
  if (S.view === "term") renderChips();
  computerScreen();
  if (S.pane.k === "code") codeFollow();
});

applyPrefs();

// ---- phone app: carries host list (deck.json) and failover setting (app.json) ----
const Fs = window.Capacitor?.Plugins.Filesystem;
/** @param {CapacitorPlugin} fs @param {string} path @returns {Promise<Record<string, unknown>>} */
async function fsReadJson(fs, path) {
  try {
    const { data } = await fs.readFile({ path, directory: "DATA", encoding: "utf8" });
    const val = /** @type {unknown} */ (JSON.parse(typeof data === "string" ? data : "{}"));
    return val && typeof val === "object" ? /** @type {Record<string, unknown>} */ (val) : {};
  } catch {
    return {};
  }
}
/** @param {CapacitorPlugin} fs @param {string} path @param {unknown} val */
const fsWriteJson = (fs, path, val) => fs.writeFile({ path, data: JSON.stringify(val), directory: "DATA", encoding: "utf8", recursive: true });
/** @param {HostInfo} x */
function appUrl(x) {
  const web = x.web || x.url || "";
  if (!x.linked && /^https:\/\//.test(web)) return new URL(web).origin;
  return x.iroh ? `iroh:${x.iroh}` : "";
}
/** @param {CapacitorPlugin} fs */
async function carryDeck(fs) {
  /** @type {HostsInfo} */
  const info = await api("GET", "/api/hosts");
  const hosts = info.hosts.flatMap((x) => {
    const url = appUrl(x);
    return url ? [{ name: x.name, url, ...(x.iroh ? { key: x.iroh } : {}) }] : [];
  });
  /** @type {{ order?: string[] }} */
  const site = await api("GET", "/api/site").catch(() => ({})); // an older host has no /api/site
  await fsWriteJson(fs, "deck.json", { name: info.alias || info.current, hosts, order: site.order || [] });
}
if (Fs) {
  const box = $("#setfailover"), sw = /** @type {HTMLInputElement} */ (box.querySelector("input"));
  box.hidden = false;
  void fsReadJson(Fs, "app.json").then((app) => { sw.checked = app.failover !== false; });
  sw.onchange = async () => {
    const app = await fsReadJson(Fs, "app.json");
    await fsWriteJson(Fs, "app.json", { ...app, failover: sw.checked });
  };
  carryDeck(Fs).catch((e) => console.warn("deck carry: the app keeps its last host list", e));
}

// ---- boot: the host's data, then the saved session ----
void loadButtons();
const hostsReady = loadHosts();
void loadPlugins();
preloadModels();
const prefsReady = loadPrefs();
void prefsReady.then(async () => {
  if (!S.prefs.fresh) return;
  const me = await fetch("/api/me").then((r) => /** @type {Promise<{ local?: boolean }>} */ (r.json())).catch(() => null);
  if (me?.local) $("#hostask").showModal();
});
/** @param {boolean} hosting */
async function answerHosting(hosting) {
  $("#hostask").close();
  await saveSetting({ hosting });
  if (!hosting) { toast("Client only: this PC will connect to sessions on your other hosts."); return; }
  $("#loginasklist").replaceChildren();
  $("#loginask").showModal();
  await renderLogins($("#loginasklist"), { fresh: true, only: HOME_HOST });
}
$("#hostaskyes").onclick = () => answerHosting(true);
$("#hostaskno").onclick = () => answerHosting(false);
$("#loginaskdone").onclick = () => $("#loginask").close();
$("#hostask").addEventListener("cancel", (e) => e.preventDefault());

// ---- local file links (file://): always ask in a modal dialog before opening or downloading ----
/** @typedef {{ path: string; dir: string; name: string; size: number; type: string; inline: boolean; text: boolean; can_reveal: boolean; reveal_label: string }} FileInfo */
/** @typedef {{ host: string; line: number; folder: string }} FileAt */
let fileDlgSeq = 0;
/** @param {FileInfo} info */
function fileTypeLabel(info) {
  if (info.type === "application/pdf") return "PDF";
  if (info.type.startsWith("image/")) return "Image";
  if (info.text) return "Text";
  return info.type && info.type !== "application/octet-stream" ? info.type : "";
}
/** @param {string} path @param {number} line @param {string} host */
function resetFileDialog(path, line, host) {
  const baseName = path.split(/[\\/]/).filter(Boolean).pop() || "File";
  $("#filedlgtitle").textContent = line ? `${baseName}:${line}` : baseName;
  $("#filedlgpath").textContent = path;
  $("#filedlgmeta").textContent = `Checking on ${host}…`;
  $("#filedlgerr").textContent = "";
  const dl = $("#filedlgdl");
  dl.hidden = true; dl.disabled = false; dl.textContent = "Download";
  $("#filedlgopen").hidden = true; $("#filedlgopen").removeAttribute("href");
  $("#filedlgcode").hidden = true;
  $("#filedlgreveal").hidden = true; $("#filedlgreveal").disabled = false;
  $("#filedlgcopy").onclick = () => copyText(path).then(() => toast("Copied path")).catch(() => toast("Copy failed"));
  $("#filedlgcancel").onclick = () => $("#filedlg").close();
}
/** @param {FileInfo} info @param {string} host */
function offerReveal(info, host) {
  const btn = $("#filedlgreveal"), label = info.reveal_label || "Reveal in Explorer";
  btn.textContent = label;
  btn.hidden = false;
  btn.onclick = async () => {
    btn.disabled = true;
    try {
      await api("POST", `${hostBase(host)}/api/file/reveal`, { path: info.path });
      $("#filedlg").close();
      toast(label);
    } catch (err) {
      $("#filedlgerr").textContent = errText(err) || "Could not reveal file";
    } finally {
      btn.disabled = false;
    }
  };
}
// Open in Code: under the session's folder when the file is inside it, else in the file's own folder.
/** @param {FileInfo} info @param {FileAt} at */
function openInCode(info, { host, line, folder }) {
  $("#filedlg").close();
  const norm = folder.replace(/\\/g, "/").replace(/\/+$/, "");
  const inside = norm && info.path.toLowerCase().startsWith(`${norm.toLowerCase()}/`);
  if (S.view !== "term") show("term");
  if (S.pane.k !== "code") setPane({ k: "code" });
  void (inside ? openCodeFile(host, norm, info.path.slice(norm.length + 1), line) : openCodeFile(host, info.dir, info.name, line));
}
/** @param {string} url @param {string} name */
async function downloadFile(url, name) {
  const btn = $("#filedlgdl");
  if (!window.Capacitor?.Plugins.Filesystem) {
    const a = h("a", { href: url, download: name });
    document.body.append(a);
    a.click();
    a.remove();
    $("#filedlg").close();
    return;
  }
  btn.disabled = true;
  btn.textContent = "Downloading…";
  try {
    const r = await fetch(url);
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const where = await saveFile(await r.blob(), name);
    $("#filedlg").close();
    if (where) toast(`Saved to ${where}`);
  } catch (err) {
    $("#filedlgerr").textContent = errText(err) || "Download failed";
  } finally {
    btn.disabled = false;
    btn.textContent = "Download";
  }
}
/** @param {FileInfo} info @param {FileAt} at */
function offerFile(info, at) {
  const summary = [fileTypeLabel(info), fmtSize(info.size), `on ${at.host}`].filter(Boolean).join(" · ");
  $("#filedlgmeta").textContent = `${summary} — open or download this file?`;
  const viewUrl = `${hostBase(at.host)}/api/file?path=${encodeURIComponent(info.path)}`;
  if (info.can_reveal) offerReveal(info, at.host);
  if (info.text && wide.matches) {
    $("#filedlgcode").hidden = false;
    $("#filedlgcode").onclick = () => openInCode(info, at);
  }
  if (info.inline) {
    const open = $("#filedlgopen");
    open.href = viewUrl;
    open.hidden = false;
    open.onclick = () => $("#filedlg").close();
  }
  $("#filedlgdl").hidden = false;
  $("#filedlgdl").onclick = () => downloadFile(`${viewUrl}&download=1`, info.name);
}
/** @param {string} path @param {FileAt} at */
async function openFileDialog(path, at) {
  const dlg = $("#filedlg");
  const seq = ++fileDlgSeq;
  resetFileDialog(path, at.line, at.host);
  if (!dlg.open) dlg.showModal();
  try {
    /** @type {FileInfo} */
    const info = await api("GET", `${hostBase(at.host)}/api/file/info?path=${encodeURIComponent(path)}`);
    if (seq === fileDlgSeq && dlg.open) offerFile(info, at);
  } catch (err) {
    if (seq !== fileDlgSeq || !dlg.open) return;
    $("#filedlgmeta").textContent = `on ${at.host}`;
    $("#filedlgerr").textContent = errText(err) || "File not found";
  }
}
$("#filedlg").addEventListener("click", (e) => { if (e.target === $("#filedlg")) $("#filedlg").close(); });
// A file link in a chat names a path on the host of the chat it sits in.
/** @param {HTMLElement} btn @returns {FileAt} */
function linkAt(btn) {
  const line = parseInt(btn.dataset.fileLine || "0", 10) || 0;
  const sessName = btn.closest("#chat2pane") && sidePane.name ? sidePane.name : S.attached;
  if (!sessName) return { host: HOME_HOST, line, folder: "" };
  return { host: hostOf(sessName), line, folder: S.sessions.find((s) => s.name === sessName)?.folder || "" };
}
document.addEventListener("click", (e) => {
  const btn = e.target instanceof Element ? e.target.closest(".cfilelink") : null;
  if (btn instanceof HTMLElement && btn.dataset.filePath) void openFileDialog(btn.dataset.filePath, linkAt(btn));
});
if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("/sw.js").catch((e) => console.warn("no offline copy", e));
}
void poll();
connectLive();
setInterval(() => { if (document.visibilityState === "visible" && !liveOn()) void poll(); }, 2000);
setInterval(() => {
  for (const el of document.querySelectorAll("[data-clock]")) {
    if (el instanceof HTMLElement) el.textContent = clock(Number(el.dataset.clock));
  }
}, 1000);
let startingTerminal = true, lastResume = 0;
// Back on screen: reconnect what is open, since a hidden page's sockets were closed.
function reconnectOpen() {
  if (S.view !== "term") return;
  if (S.attached && S.chatView?.name === S.attached) {
    S.chatView.socket = closeSocket(S.chatView.socket);
    S.ws = null;
    connectChat(S.attached);
  } else if (S.attached) {
    detach();
    void restoreTerminal();
  }
  if (S.pane.k === "chat2" && sidePane.name) {
    const cv2 = chatCache.get(sidePane.name);
    if (cv2) cv2.socket = closeSocket(cv2.socket);
    connectChat(sidePane.name);
  }
}
function resumePage() {
  const visible = document.visibilityState === "visible";
  if (visible) connectLive(); else { lastResume = 0; dropLive(); }
  if (startingTerminal) return;
  if (!visible) {
    S.ws = closeSocket(S.ws);
    for (const v of chatCache.values()) v.socket = closeSocket(v.socket);
    return;
  }
  const now = Date.now();
  if (now - lastResume < 300) return;
  lastResume = now;
  void poll();
  reconnectOpen();
}
document.addEventListener("visibilitychange", resumePage);
window.addEventListener("pageshow", resumePage);
window.addEventListener("online", resumePage);

/** @param {Pane} p */
function restorePane(p) {
  if (p.k === "plugin") {
    void hostsReady.then(() => loadPlugins()).then(() => { if (S.view === "term") setPane(p); });
  } else if (p.k === "chat2" && wide.matches) {
    wantChat2 = true;
  } else if (p.k !== "none" && (wide.matches || (p.k === "review" && p.shelf))) {
    setPane(p, { sync: false });
  }
}
void prefsReady.then(() => {
  const kept = S.prefs[sessionKey()];
  S.attached = fullName(typeof kept === "string" ? kept : null);
  useDraft(S.attached);
  const saved = loadSavedPane();
  S.chat2Wanted = saved.chat2Wanted;
  if (saved.view === "board" && !wide.matches) {
    show("board", false);
  } else {
    restorePane(saved.pane);
    show("term");
  }
  startingTerminal = false;
});
