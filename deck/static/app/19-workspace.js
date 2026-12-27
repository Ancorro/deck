// @ts-check
import { $, api, h, HOME_HOST, hostBase, toast } from "./01-core.js";
import { hostLabel, hostList } from "./13-settings.js";

/** @typedef {{ name: string; root?: string; remote?: string; branch?: string; host?: string; private?: boolean; worktree?: boolean }} RepoEntry */
/** @typedef {{ local?: RepoEntry[]; github?: RepoEntry[] }} ReposResponse */
/** @typedef {{ branches?: string[]; default?: string }} BranchesResponse */

/** @type {"folder" | "repo"} */
let wsMode = "folder";
let autoWorktree = false;
let wsHost = "";
let wsReq = 0;
let branchReq = 0;
/** @type {RepoEntry[]} */
let repoEntries = [];
/** @type {RepoEntry | null} */
let pickedRepo = null;

function hasUi() {
  return Boolean(
    document.getElementById("newrepo")
    && document.getElementById("newrepochips")
    && document.getElementById("newmodefolder")
    && document.getElementById("newmoderepo"),
  );
}

/** @param {"folder" | "repo"} mode */
function setWsMode(mode) {
  wsMode = mode;
  const isRepo = mode === "repo";
  $("#newmodefolder")?.classList.toggle("on", !isRepo);
  $("#newmoderepo")?.classList.toggle("on", isRepo);
  $("#newmodefolder")?.setAttribute("aria-pressed", String(!isRepo));
  $("#newmoderepo")?.setAttribute("aria-pressed", String(isRepo));
  const folderWrap = $("#newfolderwrap");
  const repoWrap = $("#newrepowrap");
  if (folderWrap) folderWrap.hidden = isRepo;
  if (repoWrap) repoWrap.hidden = !isRepo;
  const wt = $("#newwt");
  if (!isRepo && autoWorktree && wt) {
    wt.checked = false;
    autoWorktree = false;
  }
}

/** @param {string} val */
function repoKey(val) {
  return val.trim().replace(/\.git$/i, "").replace(/\/+$/, "").toLowerCase();
}

/** @param {RepoEntry | null | undefined} entry */
const entryHost = (entry) => entry?.host || HOME_HOST;
/** @param {HTMLInputElement | null} el */
const typed = (el) => el?.value.trim() || "";

/** @param {RepoEntry} entry */
function entryId(entry) {
  return entry.root
    ? `local:${entryHost(entry)}:${entry.root}`
    : `gh:${repoKey(entry.remote || entry.name)}`;
}

/** @param {RepoEntry} entry */
function entryOptionValue(entry) {
  if (!entry.root) return entry.remote || entry.name;
  return `${entryHost(entry)}:${entry.root}`;
}

/** @param {RepoEntry} entry */
function entryDisplayValue(entry) {
  return entry.remote || entryOptionValue(entry);
}

/** @param {RepoEntry | null} entry @param {string} chosen */
function matchesEntryBranch(entry, chosen) {
  return !chosen || (Boolean(entry?.branch) && chosen === entry?.branch);
}

/** @param {RepoEntry | null} entry */
function canSyncLocal(entry) {
  const chosen = typed($("#newbranch"));
  const srcHost = entryHost(entry);
  const targetHost = wsHost || HOME_HOST;
  return Boolean(targetHost && targetHost !== srcHost && entry?.root && matchesEntryBranch(entry, chosen));
}

/** @param {RepoEntry | null} entry @param {boolean} wanted */
function syncChoice(entry, wanted) {
  const canSync = canSyncLocal(entry), mustSync = canSync && !entry?.remote;
  return { canSync, mustSync, checked: canSync && (mustSync || wanted) };
}
/** @param {RepoEntry | null} entry @param {boolean} [autoCheck] */
function syncLocalControls(entry, autoCheck = false) {
  const wrap = $("#newsynclocalwrap");
  const box = $("#newsynclocal");
  const from = $("#newsyncfrom");
  if (!wrap || !box || !from) return;
  const { canSync, mustSync, checked } = syncChoice(entry, autoCheck ? Boolean(entry?.worktree) : box.checked);
  wrap.hidden = !canSync;
  from.textContent = hostLabel(entryHost(entry));
  box.disabled = mustSync;
  box.checked = checked;
}

function clearBranches() {
  branchReq += 1;
  $("#newbranchlist")?.replaceChildren();
}

/** @param {string} repo @param {string} [root] @param {string} [sourceHost] */
function loadBranches(repo, root = "", sourceHost = "") {
  const list = $("#newbranchlist");
  if (!list) return;
  const mine = ++branchReq;
  list.replaceChildren();
  const qs = root
    ? `root=${encodeURIComponent(root)}`
    : `repo=${encodeURIComponent(repo)}`;
  const base = root && sourceHost ? hostBase(sourceHost) : "";
  void api("GET", `${base}/api/git/branches?${qs}`).then((raw) => {
    if (mine !== branchReq) return;
    const data = /** @type {BranchesResponse} */ (raw);
    const items = (data.branches || []).map((b) => h("option", { value: b }));
    list.replaceChildren(...items);
    const branchEl = $("#newbranch");
    if (branchEl && !branchEl.value.trim() && data.default) branchEl.value = data.default;
  }).catch(() => undefined);
}

/** @param {RepoEntry} entry */
function pickRepo(entry) {
  const repoEl = $("#newrepo");
  const branchEl = $("#newbranch");
  if (!repoEl || !branchEl) return;
  pickedRepo = entry;
  repoEl.value = entryDisplayValue(entry);
  branchEl.value = entry.branch || "";
  const id = entryId(entry);
  for (const el of $("#newrepochips")?.children || []) {
    if (el instanceof HTMLElement) el.classList.toggle("on", el.dataset.key === id);
  }
  syncLocalControls(entry, true);
  loadBranches(entry.remote || "", entry.root || "", entryHost(entry));
}

/** @typedef {{ host: string; data: ReposResponse }} RepoSource */
/** @param {RepoSource[]} sources */
function localRepos(sources) {
  /** @type {Map<string, RepoEntry>} */
  const found = new Map();
  for (const { host, data } of sources) {
    for (const raw of data.local || []) {
      const entry = { ...raw, host: host || entryHost(raw) };
      const id = entryId(entry);
      if (!found.has(id)) found.set(id, entry);
    }
  }
  return [...found.values()];
}
/** GitHub repositories that no host has a copy of. @param {RepoSource[]} sources @param {RepoEntry[]} locals */
function remoteRepos(sources, locals) {
  const seen = new Set(locals.filter((e) => e.remote).map((e) => repoKey(e.remote || "")));
  /** @type {RepoEntry[]} */
  const found = [];
  for (const entry of sources.flatMap(({ data }) => data.github || [])) {
    const key = repoKey(entry.remote || entry.name);
    if (!key || seen.has(key)) continue;
    seen.add(key);
    found.push(entry);
  }
  return found;
}
/** @param {RepoSource[]} sources */
function mergeRepos(sources) {
  const locals = localRepos(sources);
  return [...locals.filter((e) => e.worktree), ...locals.filter((e) => !e.worktree), ...remoteRepos(sources, locals)];
}

function renderRepoChips() {
  const box = $("#newrepochips");
  if (!box) return;
  const list = $("#newrepolist");
  if (list) {
    list.replaceChildren(...repoEntries.map((entry) => {
      const label = entry.root
        ? `${entry.name} (${hostLabel(entry.host || HOME_HOST)}${entry.branch ? `: ${entry.branch}` : ""}${entry.remote ? ` · ${entry.remote}` : ""})`
        : entry.name;
      return h("option", { value: entryOptionValue(entry), label });
    }));
  }
  const chips = repoEntries.slice(0, 12);
  const nameCounts = new Map();
  for (const e of chips) {
    const base = e.name.split("/").pop() || e.name;
    nameCounts.set(base, (nameCounts.get(base) || 0) + 1);
  }
  box.replaceChildren(...chips.map((entry) => {
    const base = entry.name.split("/").pop() || entry.name;
    const label = (nameCounts.get(base) || 0) > 1 && entry.host
      ? `${base} (${hostLabel(entry.host)})`
      : base;
    const tip = entry.root
      ? `${entry.host || HOME_HOST}: ${entry.root}${entry.branch ? ` (${entry.branch})` : ""}`
      : (entry.remote || entry.name);
    const chip = h("button", {
      type: "button",
      class: "fchip",
      title: tip,
      onclick: () => pickRepo(entry),
    }, label);
    chip.dataset.key = entryId(entry);
    return chip;
  }));
}

/** @param {string} host @param {string} path @returns {Promise<RepoSource>} */
async function fetchRepos(host, path) {
  try {
    return { host, data: /** @type {ReposResponse} */ (await api("GET", path)) };
  } catch { return { host, data: {} }; }
}
/** @param {number} request */
async function loadRepos(request) {
  const peers = hostList.filter((x) => !x.temp && !x.current && x.name !== HOME_HOST && (x.url || x.via));
  const sources = await Promise.all([
    fetchRepos(HOME_HOST, "/api/git/repos?github=1"),
    ...peers.map((p) => fetchRepos(p.name, `${hostBase(p.name)}/api/git/repos`)),
  ]);
  if (wsReq !== request) return;
  repoEntries = mergeRepos(sources);
  renderRepoChips();
}
function clearRepoFields() {
  for (const el of [$("#newrepo"), $("#newbranch")]) if (el) el.value = "";
  $("#newrepochips")?.replaceChildren();
  $("#newrepolist")?.replaceChildren();
  clearBranches();
  syncLocalControls(null);
}
/** @param {string} host @param {number} request */
function initNewWorkspace(host, request) {
  if (!hasUi()) return;
  autoWorktree = false;
  wsHost = host || HOME_HOST;
  wsReq = request;
  pickedRepo = null;
  repoEntries = [];
  clearRepoFields();
  const isTemp = Boolean(hostList.find((x) => x.name === wsHost)?.temp);
  setWsMode(isTemp ? "repo" : "folder");
  const wt = document.getElementById("newwt");
  if (isTemp && wt instanceof HTMLInputElement) {
    wt.checked = true;
    autoWorktree = true;
  }
  void loadRepos(request);
}

const isRepoMode = () => hasUi() && wsMode === "repo";

/** The picked repository, unless its name was typed over. @param {string} repo */
function activeEntry(repo) {
  if (!pickedRepo) return null;
  return repo === entryDisplayValue(pickedRepo) || repo === entryOptionValue(pickedRepo) ? pickedRepo : null;
}
/** Whether to start from the copy on a Deck host, not from the remote. @param {RepoEntry} entry @param {string} branch */
function usesLocalCopy(entry, branch) {
  if (!entry.root) return false;
  if ($("#newsynclocal")?.checked && canSyncLocal(entry)) return true;
  return entryHost(entry) === (wsHost || HOME_HOST) && (!entry.remote || Boolean(entry.worktree)) && matchesEntryBranch(entry, branch);
}
const wantsWorktree = () => $("#newwt")?.checked ?? true;
/** @returns {WorkspaceSpec | null} */
function selectedWorkspace() {
  const repo = isRepoMode() ? typed($("#newrepo")) : "";
  if (!repo) return null;
  const branch = typed($("#newbranch"));
  const active = activeEntry(repo);
  const spec = { repo: active?.remote || repo, branch, worktree: wantsWorktree() };
  if (active && usesLocalCopy(active, branch)) {
    return { ...spec, sourceHost: entryHost(active), sourceRoot: active.root, syncLocal: true };
  }
  return active?.root && !active.remote ? null : spec;
}

/** Copies a repository, with its uncommitted edits, to the target host. @param {string} targetHost @param {WorkspaceSpec} ws @param {string} hint */
async function sendWorkspace(targetHost, ws, hint) {
  const repo = ws.repo || "repository", label = hostLabel(targetHost);
  toast(ws.sourceHost === targetHost ? `Preparing ${repo} on ${label}…` : `Syncing ${repo} to ${label}…`);
  /** @type {{ path?: string }} */
  const res = await api("POST", `${hostBase(ws.sourceHost)}/api/git/workspace/send`, {
    root: ws.sourceRoot,
    target_host: targetHost,
    branch: ws.branch || "",
    worktree: ws.worktree !== false,
    include_uncommitted: true,
    session_hint: hint,
  });
  return res.path || "";
}
/** @param {string} host @param {WorkspaceSpec} ws @param {string} hint @returns {Promise<{ cwd: string; workspacePayload: { repo: string; branch: string; worktree: boolean } | null }>} */
async function prepareWorkspaceForHost(host, ws, hint) {
  if (ws.syncLocal && ws.sourceRoot) {
    return { cwd: await sendWorkspace(host || HOME_HOST, ws, hint), workspacePayload: null };
  }
  return {
    cwd: "",
    workspacePayload: { repo: ws.repo || "", branch: ws.branch || "", worktree: ws.worktree !== false },
  };
}

/** @param {RepoEntry[]} list @param {(e: RepoEntry) => boolean} pred */
function pickPreferred(list, pred) {
  const targetHost = wsHost || HOME_HOST;
  return list.find((e) => pred(e) && !e.worktree && (e.host || HOME_HOST) === targetHost)
    || list.find((e) => pred(e) && !e.worktree && (e.host || HOME_HOST) === HOME_HOST)
    || list.find((e) => pred(e) && !e.worktree)
    || list.find(pred)
    || null;
}

/** @param {string} val */
function findMatchingRepo(val) {
  const low = val.trim().toLowerCase();
  if (!low) return null;
  const key = repoKey(val);
  return repoEntries.find((e) => entryOptionValue(e).toLowerCase() === low)
    || pickPreferred(repoEntries, (e) => Boolean(e.root) && e.root?.toLowerCase() === low)
    || pickPreferred(repoEntries, (e) => e.name.toLowerCase() === low)
    || pickPreferred(repoEntries, (e) => Boolean(e.remote) && repoKey(e.remote || "") === key)
    || pickPreferred(repoEntries, (e) => repoKey(e.name) === key);
}

function wireWorkspaceUi() {
  if (!hasUi()) return;
  $("#newmodefolder")?.addEventListener("click", () => setWsMode("folder"));
  $("#newmoderepo")?.addEventListener("click", () => setWsMode("repo"));
  $("#newwt")?.addEventListener("change", () => { autoWorktree = false; });
  $("#newbranch")?.addEventListener("input", () => syncLocalControls(pickedRepo));
  $("#newbranch")?.addEventListener("change", () => syncLocalControls(pickedRepo));
  $("#newrepo")?.addEventListener("change", () => {
    const val = $("#newrepo")?.value.trim() || "";
    const match = findMatchingRepo(val);
    if (match) {
      pickRepo(match);
      return;
    }
    pickedRepo = null;
    syncLocalControls(null);
    if (val) loadBranches(val);
    else clearBranches();
  });
}

wireWorkspaceUi();

export { initNewWorkspace, isRepoMode, prepareWorkspaceForHost, selectedWorkspace };
