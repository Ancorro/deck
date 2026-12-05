// ---- start: what runs once the whole script is in ----
import {
  $, HOME_HOST, api, attached, chat2On, chatView, codeOn, clock, connectLive, dropLive, fullName,
  liveOn, poll, prefs, registerCoreHooks, sessions, setAttached, setWs, toast, view, wide, ws,
} from "./01-core.js";
import { applyPrefs, computerScreen, loadPrefs, sessionKey, setBoard, setScreen, show } from "./02-prefs.js";
import { showPairGate } from "./03-pairing.js";
import { loadButtons, renderPad } from "./04-pad.js";
import { renaming, renderChips } from "./05-tabs.js";
import { detach, restoreTerminal } from "./06-terminal.js";
import { chat2Name, chatCache, chatShell, connectChat, noteChats, pruneChatCopies, setChat2, syncChat2Picker } from "./07-chat.js";
import { hasAnyAttachments, preloadModels, useDraft } from "./09-composer.js";
import { loadBoard, loadShelf, renderProjBar, shelfOpen } from "./10-shelf.js";
import { openDoc, openWeb, setReview, setWeb } from "./11-review.js";
import { codeDirty, codeFollow, setCode } from "./12-code.js";
import { hostList, loadHosts, renderLogins, saveSetting } from "./13-settings.js";
import { loadPlugins, setPlugins } from "./13-plugins.js";

let boardSeq = null;
registerCoreHooks({
  onSyncChange: () => { loadPrefs(); loadButtons(); loadHosts(); if (shelfOpen || chatShell) loadShelf(); },
  hasAnyAttachments,
  isRenaming: () => renaming,
  codeDirty,
  remoteHost: () => hostList.find((x) => !x.current && x.url)?.name || "",
  showPairGate,
  onSessions: (_list, rev) => {
    pruneChatCopies();
    noteChats(sessions);
    renderProjBar();
    syncChat2Picker();
    if (wantChat2 && wide.matches && !chat2On && sessions.some((s) => s.chat && !s.draft)) {
      wantChat2 = false;
      setChat2(true);
    }
    if (rev !== boardSeq) { boardSeq = rev; loadBoard(true); } else loadBoard();
  },
  onRender: () => {
    renderPad();
    if (view === "term") renderChips();
    computerScreen();
    if (codeOn) codeFollow();
  },
});

applyPrefs();

// ---- phone app: carries host list (deck.json) and failover setting (app.json) ----
const Fs = window.Capacitor?.Plugins?.Filesystem;
const fsRead = async (path) => {
  try { return (await Fs.readFile({ path, directory: "DATA", encoding: "utf8" })).data; } catch { return null; }
};
const fsWrite = (path, data) => Fs.writeFile({ path, data, directory: "DATA", encoding: "utf8", recursive: true });
if (Fs) {
  const box = $("#setfailover"), sw = box.querySelector("input");
  const parseJson = (raw) => { try { return JSON.parse(raw || "{}") || {}; } catch { return {}; } };
  box.hidden = false;
  fsRead("app.json").then((raw) => { sw.checked = parseJson(raw).failover !== false; });
  sw.onchange = async () => {
    const appPrefs = parseJson(await fsRead("app.json"));
    appPrefs.failover = sw.checked;
    await fsWrite("app.json", JSON.stringify(appPrefs));
  };
}
async function carryDeck() {
  if (!Fs) return;
  try {
    const info = await api("GET", "/api/hosts");
    const hosts = info.hosts.map((x) => {
      const web = x.web || x.url;
      const url = !x.linked && /^https:\/\//.test(web) ? new URL(web).origin : x.iroh ? `iroh:${x.iroh}` : "";
      return url && { name: x.name, url, ...(x.iroh ? { key: x.iroh } : {}) };
    }).filter(Boolean);
    let order = [];
    try { order = (await api("GET", "/api/site")).order || []; } catch { /* an older host */ }
    await fsWrite("deck.json", JSON.stringify({ name: info.alias || info.current, hosts, order }));
  } catch (e) { console.warn("deck carry", e); }
}
carryDeck();

// ---- boot: the host's data, then the saved session ----
loadButtons();
const hostsReady = loadHosts();
loadPlugins();
preloadModels();
const prefsReady = loadPrefs();
prefsReady.then(async () => {
  if (!prefs.fresh) return;
  const me = await fetch("/api/me").then((r) => r.json()).catch(() => null);
  if (me?.local) $("#hostask").showModal();
});
for (const [btn, hosting] of [["#hostaskyes", true], ["#hostaskno", false]]) $(btn).onclick = async () => {
  $("#hostask").close();
  await saveSetting({ hosting });
  if (!hosting) { toast("Client only: this PC will connect to sessions on your other hosts."); return; }
  $("#loginasklist").replaceChildren();
  $("#loginask").showModal();
  renderLogins($("#loginasklist"), { fresh: true, only: HOME_HOST });
};
$("#loginaskdone").onclick = () => $("#loginask").close();
$("#hostask").addEventListener("cancel", (e) => e.preventDefault());
if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("/sw.js").catch(() => {});
}
let lastView = "board", wantChat2 = false;
try { lastView = localStorage.getItem("deck-view") || "board"; } catch { /* default */ }
poll();
connectLive();
setInterval(() => { if (document.visibilityState === "visible" && !liveOn()) poll(); }, 2000);
setInterval(() => { for (const el of document.querySelectorAll("[data-clock]")) el.textContent = clock(+el.dataset.clock); }, 1000);
let startingTerminal = true, lastResume = 0;
function resumePage() {
  if (document.visibilityState !== "visible") { lastResume = 0; dropLive(); } else connectLive();
  if (startingTerminal) return;
  if (document.visibilityState !== "visible") {
    if (ws) { ws.onclose = null; ws.close(); setWs(null); }
    for (const v of chatCache.values()) {
      if (v.socket) { v.socket.onclose = null; v.socket.close(); v.socket = null; }
    }
    return;
  }
  const now = Date.now();
  if (now - lastResume < 300) return;
  lastResume = now;
  poll();
  if (view === "term" && attached && chatView?.name === attached) {
    const v = chatView;
    if (v.socket) { v.socket.onclose = null; v.socket.close(); v.socket = null; setWs(null); }
    connectChat(attached);
  } else if (view === "term" && attached) {
    detach();
    restoreTerminal();
  }
  if (view === "term" && chat2On && chat2Name) {
    const cv2 = chatCache.get(chat2Name);
    if (cv2?.socket) { cv2.socket.onclose = null; cv2.socket.close(); cv2.socket = null; }
    connectChat(chat2Name);
  }
}
document.addEventListener("visibilitychange", resumePage);
window.addEventListener("pageshow", resumePage);
window.addEventListener("online", resumePage);

(async () => {
  await prefsReady;
  setAttached(fullName(prefs[sessionKey()] || null));
  useDraft(attached);
  const wantBoardOrScreen = wide.matches && (lastView === "screen" || lastView === "board");
  if (!wantBoardOrScreen && wide.matches) {
    try {
      const was = localStorage.getItem("deck-review"), page = localStorage.getItem("deck-web");
      const code = JSON.parse(localStorage.getItem("deck-code") || "null");
      const plug = JSON.parse(localStorage.getItem("deck-plugins") || "null");
      if (code?.on) setCode(true);
      else if (page) { setWeb(true, { sync: false }); if (page !== "1") openWeb(page, { showTerm: false }); }
      else if (plug?.on || was) {
        const pid = plug?.on ? (plug.id || "") : "shelf";
        hostsReady.then(() => loadPlugins()).then(() => {
          if (view !== "term") return;
          setPlugins(true, pid);
          if (pid === "shelf" && was && was !== "1") openDoc(was);
        });
      } else if (localStorage.getItem("deck-chat2-open") === "1" && lastView === "term") {
        wantChat2 = true;
      }
    } catch { /* private mode */ }
  } else if (!wide.matches && lastView !== "board") {
    try {
      const plug = JSON.parse(localStorage.getItem("deck-plugins") || "null");
      if (plug?.on) {
        const pid = plug.id || "";
        hostsReady.then(() => loadPlugins()).then(() => { if (view === "term") setPlugins(true, pid); });
      }
    } catch { /* private mode */ }
  }
  if (lastView === "screen" && wide.matches) { setWeb(false); setReview(false); setCode(false); setBoard(false); setScreen(true); }
  else if (lastView === "board" && wide.matches) { setWeb(false); setReview(false); setCode(false); setScreen(false); setBoard(true); }
  if (lastView === "board" && !wide.matches) show("board", false); else show("term");
  startingTerminal = false;
})();
