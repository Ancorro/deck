// @ts-check
import {
  $, api, closestEl, confirmTwice, errText, fmtSize, h, HOME_HOST, hostBase, hostOf, readJson, readKey, S, shownTheme,
  toast, writeJson, writeKey,
} from "./01-core.js";
import { setPane } from "./02-prefs.js";
import { attachQuote } from "./09-composer.js";
import { canLeaveDoc, syncCodeOtherDocs } from "./11-review.js";
import { hostList } from "./13-settings.js";

/** @typedef {{ shown?: string; pinned?: boolean; root?: CodeRoot | null; tabs?: { key: string; host: string; root: string; path: string; name: string }[] }} SavedCode */
/** @typedef {{ host: string; root: string; rootKey: string; open: Set<string>; shownPath: string }} TreeCtx */

/** @type {CodeRoot | null} */
let codeRoot = null;
let codePinned = false;
/** @type {Map<string, Set<string>>} */
const codeOpen = new Map();
/** @type {CodeTab[]} */
let codeTabs = [];
let codeShown = "", cmShownKey = "";
/** @type {Promise<CmLib> | null} */
let cmLib = null;
/** @type {CmEditorView | null} */
let cmView = null;
/** @type {Map<string, Promise<CmExtension>>} */
const cmLangs = new Map();
/** @type {ReturnType<typeof setInterval> | number} */
let codeWatch = 0;
let codeBusy = false;
let treeSeq = 0, showSeq = 0;

{
  const s = readJson("deck-code", /** @type {SavedCode | null} */ (null));
  if (s?.tabs) codeTabs = s.tabs.map((t) => ({ ...t, state: null, dirty: false }));
  if (s?.shown) codeShown = s.shown;
  if (s?.root && s.pinned) { codeRoot = s.root; codePinned = true; }
}
/** @param {string} host @param {string} root @param {string} path */
const codeKey = (host, root, path) => `${host}|${root}|${path}`;
/** @param {string} root @param {string} path */
const codeQ = (root, path) => `root=${encodeURIComponent(root)}&path=${encodeURIComponent(path)}`;
function saveCode() {
  writeJson("deck-code", {
    shown: codeShown, pinned: codePinned, root: codePinned ? codeRoot : null,
    tabs: codeTabs.filter((t) => !t.deleted).map(({ key, host, root, path, name }) => ({ key, host, root, path, name })),
  });
}
const codeDirty = () => codeTabs.some((t) => t.dirty);
const syncCodeDirty = () => { S.codeDirty = codeDirty(); };
window.addEventListener("beforeunload", (e) => {
  if (!codeDirty()) return;
  e.preventDefault();
  e.returnValue = "";
});

function enterCode() {
  writeKey("deck-review-part", "code");
  $("#app").classList.add("coding");
  $("#codepane").hidden = false;
  $("#codetree").hidden = false;
  saveCode();
  codeFollow();
  renderCodeTabs();
  void syncCodeOtherDocs();
  if (codeShown) void showCodeTab(codeShown);
  void refreshGit();
}
function leaveCode() {
  $("#app").classList.remove("coding");
  $("#codepane").hidden = true;
  $("#codetree").hidden = true;
  clearInterval(codeWatch);
  codeWatch = 0;
  saveCode();
}
/** @param {boolean} on */
function setCode(on) {
  if (on) setPane({ k: "code" });
  else if (S.pane.k === "code") setPane({ k: "none" });
}

let codeTreeFor = "";
function attachedRoot() {
  if (!S.attached) return null;
  const s = S.sessions.find((x) => x.name === S.attached);
  return s?.folder ? { host: s.host || HOME_HOST, root: s.folder } : null;
}
/** @param {boolean} force */
function syncRootFromSession(force) {
  if (codePinned && !force) return;
  const next = attachedRoot();
  if (!next) return;
  if (!force && next.host === codeRoot?.host && next.root === codeRoot.root) return;
  codeRoot = next;
  codePinned = false;
  saveCode();
}
function codeFollow(force = false) {
  if (S.pane.k !== "code") return;
  syncRootFromSession(force);
  const rootKey = codeRoot ? `${codeRoot.host}|${codeRoot.root}` : "";
  if (!force && codeTreeFor === rootKey) return;
  void renderCodeTree();
  void refreshGit();
}
/** @type {Map<string, CodeListing>} */
const codeFolders = new Map();
/** @param {string} path @param {string} host @param {string} root @returns {Promise<CodeListing>} */
async function codeList(path, host, root) {
  const r = /** @type {CodeListing} */ (await api("GET", `${hostBase(host)}/api/code/list?${codeQ(root, path)}`));
  const k = `${host}|${root}|${path}`;
  codeFolders.delete(k);
  codeFolders.set(k, r);
  const oldest = codeFolders.keys().next().value;
  if (codeFolders.size > 50 && oldest !== undefined) codeFolders.delete(oldest);
  return r;
}
/** @param {CodeEntry} e @param {string} p @param {number} depth @param {Set<string>} open */
function dirTreeBtn(e, p, depth, open) {
  const isOpen = open.has(p);
  return h("button", {
    type: "button", class: `coderow codedir${e.heavy ? " heavy" : ""}${isOpen ? " open" : ""}`,
    style: `--depth:${depth}`, title: p,
    onclick: () => { if (isOpen) open.delete(p); else open.add(p); void renderCodeTree(); },
  }, h("span", { class: "codechev", "aria-hidden": "true" }, isOpen ? "▾" : "▸"), h("span", { class: "codename" }, e.name));
}
/** @param {CodeEntry} e @param {string} p @param {number} depth @param {TreeCtx} ctx */
function fileTreeBtn(e, p, depth, ctx) {
  const sizeNote = e.size != null ? ` (${fmtSize(e.size)})` : "";
  return h("button", {
    type: "button", class: `coderow codefile${p === ctx.shownPath ? " on" : ""}`,
    style: `--depth:${depth}`, title: `${p}${sizeNote}`, "data-path": p,
    onclick: () => void openCodeFile(ctx.host, ctx.root, p),
  }, h("span", { class: "codechev", "aria-hidden": "true" }), h("span", { class: "codename" }, e.name));
}
/** @param {string} path @param {number} depth @param {TreeCtx} ctx @returns {Promise<HTMLElement[]>} */
async function treeRows(path, depth, ctx) {
  let r = codeFolders.get(`${ctx.rootKey}|${path}`);
  if (!r) {
    try { r = await codeList(path, ctx.host, ctx.root); }
    catch (e) { return [h("div", { class: "codenone", style: `--depth:${depth}` }, errText(e))]; }
  }
  /** @type {HTMLElement[]} */
  const out = [];
  for (const e of r.entries) {
    const p = path ? `${path}/${e.name}` : e.name;
    if (e.dir) {
      out.push(dirTreeBtn(e, p, depth, ctx.open));
      if (ctx.open.has(p)) out.push(...await treeRows(p, depth + 1, ctx));
    } else {
      out.push(fileTreeBtn(e, p, depth, ctx));
    }
  }
  if (r.more) out.push(h("div", { class: "codenone", style: `--depth:${depth}` }, `${r.more} more not shown`));
  if (!r.entries.length && !path) out.push(h("div", { class: "codenone" }, "Empty folder"));
  return out;
}
/** @param {string} host @param {string} root */
function showTreeHead(host, root) {
  const head = $("#codetreepath");
  head.value = host === HOME_HOST ? root : `${host}: ${root}`;
  head.title = head.value;
  requestAnimationFrame(() => { if (document.activeElement !== head) head.scrollLeft = head.scrollWidth; });
}
/** @param {string} rootKey */
function clearCachedRoot(rootKey) {
  for (const k of [...codeFolders.keys()]) if (k.startsWith(`${rootKey}|`)) codeFolders.delete(k);
}
async function renderCodeTree(fresh = false) {
  const box = $("#codetreelist"), head = $("#codetreepath");
  codeTreeFor = codeRoot ? `${codeRoot.host}|${codeRoot.root}` : "";
  if (!codeRoot) {
    head.value = ""; head.title = "";
    box.replaceChildren(h("p", { class: "codehint" }, "Open a session to see its folder, or type a folder's path above."));
    return;
  }
  const { host, root } = codeRoot, rootKey = `${host}|${root}`;
  showTreeHead(host, root);
  const open = codeOpen.get(rootKey) || new Set([""]);
  codeOpen.set(rootKey, open);
  if (fresh) clearCachedRoot(rootKey);
  const shownPath = codeTabs.find((t) => t.key === codeShown)?.path || "";
  const mine = ++treeSeq;
  const list = await treeRows("", 0, { host, root, rootKey, open, shownPath });
  if (mine !== treeSeq) return;
  const keep = box.scrollTop;
  box.replaceChildren(...list);
  box.scrollTop = keep;
}
/** @param {string | null | undefined} p */
const normDir = (p) => String(p || "").replace(/\\/g, "/").replace(/\/+$/, "");
/** @param {string} root @param {string} rel */
const fullCodePath = (root, rel) => `${normDir(root)}/${String(rel || "").replace(/^\/+/, "")}`;
/** @param {string} v @returns {CodeRoot} */
function parseTreeInput(v) {
  const m = v.match(/^([\w.-]+):\s+(.+)$/);
  const matchedHost = m && hostList.some((x) => x.name === m[1]) ? m[1] : "";
  const host = matchedHost || codeRoot?.host || hostOf(S.attached || "") || HOME_HOST;
  const root = (matchedHost && m ? m[2] : v).replace(/\\/g, "/");
  return { host, root };
}
$("#codetreeform").onsubmit = (e) => {
  e.preventDefault();
  const v = $("#codetreepath").value.trim();
  if (!v) { codePinned = false; codeRoot = null; codeFollow(true); saveCode(); return; }
  codeRoot = parseTreeInput(v);
  codePinned = true;
  tabGitCache.clear();
  saveCode();
  void renderCodeTree(true);
  void refreshGit(true);
};
$("#codetreepath").addEventListener("blur", (e) => {
  if (e.target instanceof HTMLElement) e.target.scrollLeft = e.target.scrollWidth;
});
if (typeof ResizeObserver === "function") new ResizeObserver(() => {
  const p = $("#codetreepath");
  if (document.activeElement !== p) p.scrollLeft = p.scrollWidth;
}).observe($("#codetreepath"));
$("#codetreereload").onclick = () => { tabGitCache.clear(); void renderCodeTree(true); void refreshGit(true); };
$("#codetreesession").onclick = () => { codePinned = false; codeFollow(true); };
$("#codetreeup").onclick = () => {
  if (!codeRoot) return;
  const r = codeRoot.root.length > 1 ? codeRoot.root.replace(/\/+$/, "") : codeRoot.root;
  if (!r || r === "/" || /^[A-Za-z]:$/.test(r)) return;
  const i = r.lastIndexOf("/");
  if (i < 0) return;
  const up = i === 0 ? "/" : r.slice(0, i);
  codeRoot = { host: codeRoot.host, root: /^[A-Za-z]:$/.test(up) ? `${up}/` : up };
  codePinned = true;
  tabGitCache.clear();
  saveCode();
  void renderCodeTree();
  void refreshGit(true);
};

/** @returns {Promise<CmLib>} */
function loadCodeMirror() {
  cmLib ||= Promise.all([
    import("@codemirror/state"),
    import("@codemirror/view"),
    import("@codemirror/commands"),
    import("@codemirror/language"),
    import("@codemirror/search"),
    import("@codemirror/autocomplete"),
    import("@codemirror/merge"),
    import("@lezer/highlight"),
  ]).then(([state, view, commands, language, search, autocomplete, merge, highlight]) => ({
    state, view, commands, language, search, autocomplete, merge, highlight,
  })).catch((e) => { cmLib = null; throw e; });
  return cmLib;
}
/** @param {string} mode @returns {Promise<Record<string, unknown>>} */
async function importLegacyMode(mode) {
  const raw = /** @type {unknown} */ (await import(`@codemirror/legacy-modes/mode/${mode}`));
  return /** @type {Record<string, unknown>} */ (raw);
}
/** @param {string} mode @param {string} name @returns {(L: CmLib) => Promise<CmExtension>} */
const LEGACY = (mode, name) => async (L) => L.language.StreamLanguage.define((await importLegacyMode(mode))[name]);
/** @type {[RegExp, (L: CmLib) => Promise<CmExtension>][]} */
const CODE_LANGS = [
  [/\.(m?js|cjs|jsx)$/i, async () => (await import("@codemirror/lang-javascript")).javascript({ jsx: true })],
  [/\.(ts|mts|cts|tsx)$/i, async () => (await import("@codemirror/lang-javascript")).javascript({ typescript: true, jsx: true })],
  [/\.(py|pyw|pyi)$/i, async () => (await import("@codemirror/lang-python")).python()],
  [/\.(json|jsonc|ipynb|webmanifest)$/i, async () => (await import("@codemirror/lang-json")).json()],
  [/\.(md|markdown|mdx)$/i, async () => (await import("@codemirror/lang-markdown")).markdown()],
  [/\.(html?|xhtml|vue|svelte)$/i, async () => (await import("@codemirror/lang-html")).html()],
  [/\.(css|scss|less)$/i, async () => (await import("@codemirror/lang-css")).css()],
  [/\.(c|h|cc|cpp|cxx|hpp|hh|hxx|ino|cu|cuh)$/i, async () => (await import("@codemirror/lang-cpp")).cpp()],
  [/\.rs$/i, async () => (await import("@codemirror/lang-rust")).rust()],
  [/\.go$/i, async () => (await import("@codemirror/lang-go")).go()],
  [/\.java$/i, async () => (await import("@codemirror/lang-java")).java()],
  [/\.(ya?ml)$/i, async () => (await import("@codemirror/lang-yaml")).yaml()],
  [/\.(xml|svg|xsd|xsl|plist|csproj|urdf|sdf|launch)$/i, async () => (await import("@codemirror/lang-xml")).xml()],
  [/\.sql$/i, async () => (await import("@codemirror/lang-sql")).sql()],
  [/(\.(sh|bash|zsh|ksh)|^\.?(bashrc|bash_profile|profile|zshrc))$/i, LEGACY("shell", "shell")],
  [/\.(toml|lock)$|^(uv|Cargo|poetry)\.lock$/i, LEGACY("toml", "toml")],
  [/\.(tex|sty|cls|ltx|bib)$/i, LEGACY("stex", "stex")],
  [/\.(ps1|psm1|psd1)$/i, LEGACY("powershell", "powerShell")],
  [/(^|\.)dockerfile$|^Dockerfile(\..+)?$|^Containerfile$/i, LEGACY("dockerfile", "dockerFile")],
  [/\.lua$/i, LEGACY("lua", "lua")],
  [/\.(ini|cfg|conf|properties|env|editorconfig|gitconfig)$|^\.(env|gitattributes|gitignore)(\..*)?$/i, LEGACY("properties", "properties")],
  [/\.(diff|patch)$/i, LEGACY("diff", "diff")],
  [/\.jl$/i, LEGACY("julia", "julia")],
  [/\.(r|rmd)$/i, LEGACY("r", "r")],
  [/\.(rb|rake|gemspec)$|^(Gemfile|Rakefile)$/i, LEGACY("ruby", "ruby")],
  [/\.swift$/i, LEGACY("swift", "swift")],
  [/\.(kt|kts)$/i, LEGACY("clike", "kotlin")],
  [/\.cs$/i, LEGACY("clike", "csharp")],
  [/\.scala$/i, LEGACY("clike", "scala")],
  [/\.dart$/i, LEGACY("clike", "dart")],
  [/\.(glsl|vert|frag|hlsl|wgsl)$/i, LEGACY("clike", "shader")],
  [/\.m$/i, LEGACY("octave", "octave")],
  [/^CMakeLists\.txt$|\.cmake$/i, LEGACY("cmake", "cmake")],
  [/\.proto$/i, LEGACY("protobuf", "protobuf")],
];
/** @param {string} name @param {CmLib} L @returns {Promise<CmExtension | CmExtension[]>} */
function langFor(name, L) {
  const hit = CODE_LANGS.find(([re]) => re.test(name));
  if (!hit) return Promise.resolve([]);
  const key = String(hit[0]);
  const cached = cmLangs.get(key);
  if (cached) return cached;
  const pending = hit[1](L).catch(() => { cmLangs.delete(key); return /** @type {CmExtension} */ (/** @type {unknown} */ ([])); });
  cmLangs.set(key, pending);
  return pending;
}
/** @param {CmLib} L */
function cmTheme(L) {
  const dark = shownTheme() !== "light", t = L.highlight.tags;
  const c = dark
    ? { kw: "#c792ea", str: "#c3e88d", num: "#f78c6c", com: "#7d8b6f", fn: "#82aaff", type: "#ffcb6b", prop: "#89ddff", op: "#89ddff", head: "#ff9e64", link: "#4fd1c5", err: "#ff5370", tag: "#f07178", attr: "#ffcb6b", meta: "#8f8c84" }
    : { kw: "#7b3fb0", str: "#3d7a12", num: "#b4500f", com: "#6a7a5a", fn: "#0b5fb8", type: "#8a6500", prop: "#0b7c72", op: "#0b7c72", head: "#b4530a", link: "#0b7c72", err: "#c0392b", tag: "#c0392b", attr: "#8a6500", meta: "#7f7c74" };
  const style = L.language.HighlightStyle.define([
    { tag: [t.keyword, t.controlKeyword, t.moduleKeyword, t.operatorKeyword, t.definitionKeyword, t.modifier, t.self, t.null, t.bool, t.atom], color: c.kw },
    { tag: [t.string, t.special(t.string), t.regexp, t.character, t.inserted], color: c.str },
    { tag: [t.number, t.integer, t.float, t.unit], color: c.num },
    { tag: [t.comment, t.lineComment, t.blockComment, t.docComment], color: c.com, fontStyle: "italic" },
    { tag: [t.function(t.variableName), t.function(t.propertyName), t.macroName, t.labelName], color: c.fn },
    { tag: [t.typeName, t.className, t.namespace, t.standard(t.typeName)], color: c.type },
    { tag: [t.propertyName, t.definition(t.propertyName)], color: c.prop },
    { tag: [t.operator, t.punctuation, t.separator, t.bracket, t.angleBracket, t.squareBracket, t.paren, t.brace], color: c.op },
    { tag: [t.heading, t.heading1, t.heading2, t.heading3], color: c.head, fontWeight: "700" },
    { tag: [t.link, t.url], color: c.link, textDecoration: "underline" },
    { tag: [t.strong], fontWeight: "700" }, { tag: [t.emphasis], fontStyle: "italic" }, { tag: [t.strikethrough], textDecoration: "line-through" },
    { tag: [t.invalid, t.deleted], color: c.err },
    { tag: [t.tagName], color: c.tag }, { tag: [t.attributeName], color: c.attr },
    { tag: [t.meta, t.processingInstruction, t.annotation, t.docString], color: c.meta },
  ]);
  return [L.view.EditorView.theme({
    "&": { height: "100%", color: "var(--pane-text)", backgroundColor: "var(--pane)", fontSize: "calc(var(--codefont, 13px))" },
    ".cm-content": { fontFamily: "var(--mono, ui-monospace, monospace)", caretColor: "var(--accent)", padding: "6px 0" },
    ".cm-scroller": { fontFamily: "var(--mono, ui-monospace, monospace)", lineHeight: "1.5" },
    ".cm-gutters": { backgroundColor: "var(--pane)", color: "var(--pane-text-3)", border: "none", borderRight: "1px solid var(--pane-line)" },
    ".cm-activeLineGutter": { backgroundColor: "var(--wash)", color: "var(--pane-text-2)" },
    ".cm-activeLine": { backgroundColor: "color-mix(in srgb, var(--pane-text) 5%, transparent)" },
    "&.cm-focused .cm-cursor": { borderLeftColor: "var(--accent)", borderLeftWidth: "2px" },
    "&.cm-focused .cm-selectionBackground, .cm-selectionBackground, ::selection": { backgroundColor: "color-mix(in srgb, var(--accent) 30%, transparent) !important" },
    ".cm-panels": { backgroundColor: "var(--pane-2)", color: "var(--pane-text)" },
    ".cm-panels.cm-panels-bottom": { borderTop: "1px solid var(--pane-line)" },
    ".cm-panel input, .cm-panel button": { font: "inherit", color: "inherit" },
    ".cm-textfield": { backgroundColor: "var(--wash)", border: "1px solid var(--pane-line)", borderRadius: "4px" },
    ".cm-button": { backgroundImage: "none", backgroundColor: "var(--wash-2)", border: "none", borderRadius: "4px" },
    ".cm-searchMatch": { backgroundColor: "color-mix(in srgb, var(--accent) 22%, transparent)" },
    ".cm-searchMatch-selected": { backgroundColor: "color-mix(in srgb, var(--accent) 45%, transparent)" },
    ".cm-matchingBracket": { backgroundColor: "color-mix(in srgb, var(--accent) 25%, transparent)", outline: "none" },
    ".cm-foldPlaceholder": { backgroundColor: "var(--wash-2)", border: "none", color: "var(--pane-text-2)" },
    ".cm-tooltip": { backgroundColor: "var(--pane-2)", border: "1px solid var(--pane-line)", color: "var(--pane-text)" },
    ".cm-tooltip-autocomplete > ul > li[aria-selected]": { backgroundColor: "color-mix(in srgb, var(--accent) 35%, transparent)", color: "var(--pane-text)" },
    ".cm-changedLine, .cm-inlineChangedLine": { backgroundColor: dark ? "rgba(46, 160, 67, 0.16)" : "rgba(46, 160, 67, 0.14)" },
    ".cm-changedText": { backgroundColor: dark ? "rgba(46, 160, 67, 0.34)" : "rgba(46, 160, 67, 0.28)" },
    ".cm-deletedChunk": { backgroundColor: dark ? "rgba(248, 81, 73, 0.14)" : "rgba(248, 81, 73, 0.12)", padding: "2px 0" },
    ".cm-deletedChunk del, .cm-deletedText": { textDecoration: "none", backgroundColor: dark ? "rgba(248, 81, 73, 0.28)" : "rgba(248, 81, 73, 0.22)" },
    ".cm-changedLineGutter, .cm-inlineChangedLineGutter": { backgroundColor: "var(--ok)" },
    ".cm-deletedLineGutter": { backgroundColor: "var(--danger)" },
    ".cm-chunkButtons": { display: "flex", gap: "6px", padding: "3px 8px", justifyContent: "flex-end" },
    ".cm-chunkButtons button": { padding: "2px 8px", borderRadius: "5px", fontSize: "var(--fs-sm)", fontFamily: "var(--ui)", cursor: "pointer",
      border: "1px solid var(--pane-line)", backgroundColor: "var(--pane-2)", color: "var(--pane-text)" },
    ".cm-chunkButtons button:hover": { backgroundColor: "var(--wash-2)" },
    ".cm-collapsedLines": { padding: "3px 10px", fontSize: "var(--fs-sm)", fontFamily: "var(--ui)", color: "var(--pane-text-3)", backgroundColor: "var(--frame)" },
  }, { dark }), L.language.syntaxHighlighting(style)];
}

/** @type {{ theme: CmCompartment | null; lang: CmCompartment | null; wrap: CmCompartment | null; merge: CmCompartment | null; readOnly: CmCompartment | null }} */
const cmCompart = { theme: null, lang: null, wrap: null, merge: null, readOnly: null };
/** @param {CmLib} L */
function compartments(L) {
  cmCompart.theme ||= new L.state.Compartment();
  cmCompart.lang ||= new L.state.Compartment();
  cmCompart.wrap ||= new L.state.Compartment();
  cmCompart.merge ||= new L.state.Compartment();
  cmCompart.readOnly ||= new L.state.Compartment();
  return {
    theme: cmCompart.theme, lang: cmCompart.lang, wrap: cmCompart.wrap,
    merge: cmCompart.merge, readOnly: cmCompart.readOnly,
  };
}
let codeWrap = readKey("deck-code-wrap") === "1";
/** @param {CmLib} L @param {boolean} ro @returns {CmExtension[]} */
function readOnlyExt(L, ro) {
  return ro ? [L.state.EditorState.readOnly.of(true), L.view.EditorView.editable.of(false)] : [];
}
/** @param {CmLib} L @param {CodeTab} t @returns {CmExtension | CmExtension[]} */
function mergeExt(L, t) {
  if (!t.diffOn || t.diffBase == null) return [];
  return L.merge.unifiedMergeView({
    original: t.diffBase,
    highlightChanges: true,
    gutter: true,
    mergeControls: !t.readOnly,
    allowInlineDiffs: true,
    collapseUnchanged: { margin: 3, minSize: 4 },
  });
}
/** @param {CodeTab} t @param {string} text */
async function makeState(t, text) {
  const L = await loadCodeMirror();
  const { EditorState } = L.state;
  const { EditorView, keymap, lineNumbers, highlightActiveLine, highlightActiveLineGutter,
    drawSelection, highlightSpecialChars, rectangularSelection, crosshairCursor, dropCursor } = L.view;
  const c = compartments(L);
  return EditorState.create({ doc: text, extensions: [
    lineNumbers(), highlightActiveLineGutter(), highlightSpecialChars(), L.commands.history(), L.language.foldGutter(),
    drawSelection(), dropCursor(), EditorState.allowMultipleSelections.of(true), L.language.indentOnInput(),
    L.language.bracketMatching(), L.autocomplete.closeBrackets(), rectangularSelection(), crosshairCursor(),
    highlightActiveLine(), L.search.highlightSelectionMatches(), L.language.indentUnit.of(guessIndent(text)),
    keymap.of([{ key: "Mod-s", preventDefault: true, run: () => { void saveCodeTab(t.key); return true; } },
      ...L.autocomplete.closeBracketsKeymap, ...L.commands.defaultKeymap, ...L.search.searchKeymap, ...L.commands.historyKeymap,
      ...L.language.foldKeymap, L.commands.indentWithTab]),
    c.theme.of(cmTheme(L)), c.lang.of(await langFor(t.name, L)), c.wrap.of(codeWrap ? EditorView.lineWrapping : []),
    c.readOnly.of(readOnlyExt(L, Boolean(t.readOnly))),
    c.merge.of(mergeExt(L, t)),
    EditorView.updateListener.of((u) => { if (u.docChanged) markDirty(t); }),
  ] });
}
/** @param {string} text */
function guessIndent(text) {
  const lines = text.split("\n", 400);
  if (lines.filter((l) => l.startsWith("\t")).length > lines.filter((l) => /^ {2,}\S/.test(l)).length) return "\t";
  const steps = { 2: 0, 4: 0 };
  let prev = 0;
  for (const l of lines) {
    const m = l.match(/^( *)\S/);
    if (!m) continue;
    const d = Math.abs(m[1].length - prev);
    if (d === 2 || d === 4) steps[d]++;
    prev = m[1].length;
  }
  return " ".repeat(steps[2] > steps[4] ? 2 : 4);
}
/** @param {CodeTab} t */
function markDirty(t) {
  const dirty = t.state && cmView && cmShownKey === t.key ? cmView.state.doc.toString() !== t.saved : t.dirty;
  if (dirty === t.dirty) return;
  t.dirty = dirty;
  renderCodeTabs();
}

/** @param {string} host @param {string} root @param {string} path @param {number} [line] */
async function openCodeFile(host, root, path, line = 0) {
  const key = codeKey(host, root, path);
  const existing = codeTabs.find((t) => t.key === key);
  if (!existing) {
    codeTabs.push({ key, host, root, path, name: path.split("/").pop() || path, state: null, dirty: false });
    saveCode();
  } else if (existing.deleted) {
    Object.assign(existing, { state: null, deleted: false, readOnly: false, note: null });
    if (cmShownKey === key) cmShownKey = "";
  }
  await showCodeTab(key, line);
}
/** @param {CodeTab} t @returns {Promise<CodeFileRead>} */
function readCodeFile(t) {
  return api("GET", `${hostBase(t.host)}/api/code/file?${codeQ(t.root, t.path)}`);
}
/** @param {CodeTab} t */
function highlightTreeFile(t) {
  for (const el of document.querySelectorAll("#codetreelist .codefile")) {
    const match = el instanceof HTMLElement && t.host === codeRoot?.host && t.root === codeRoot?.root && el.dataset.path === t.path;
    el.classList.toggle("on", match);
  }
}
/** @param {CodeTab} t @param {HTMLElement} body @param {number} mine @returns {Promise<boolean>} */
async function loadTabContent(t, body, mine) {
  if (t.state || t.note) return true;
  cmShownKey = "";
  body.replaceChildren(h("p", { class: "codehint" }, "Opening…"));
  try {
    const f = await readCodeFile(t);
    if (mine !== showSeq) return false;
    if (f.big || f.binary) {
      t.note = f.big ? `${t.path} is ${fmtSize(f.size)}: too big to edit here (2 MB at most).` : `${t.path} isn't a text file.`;
      return true;
    }
    Object.assign(t, { version: f.version, eol: f.eol, bom: Boolean(f.bom), saved: f.text, mtime: f.mtime, size: f.size });
    t.state = await makeState(t, f.text);
    return mine === showSeq;
  } catch (e) {
    if (mine !== showSeq) return false;
    cmShownKey = "";
    body.replaceChildren(h("p", { class: "codehint" }, `Couldn't open ${t.path}: ${errText(e)}`));
    return false;
  }
}
/** @param {CodeTab} t @param {CmLib} L @param {number} line */
function mountEditorView(t, L, line) {
  if (!t.state) return;
  if (!cmView) cmView = new L.view.EditorView({ state: t.state });
  else cmView.setState(t.state);
  cmShownKey = t.key;
  cmView.dispatch({ effects: compartments(L).theme.reconfigure(cmTheme(L)) });
  $("#codebody").replaceChildren(cmView.dom);
  if (line > 0) {
    const ln = cmView.state.doc.line(Math.min(line, cmView.state.doc.lines));
    cmView.dispatch({ selection: { anchor: ln.from }, effects: L.view.EditorView.scrollIntoView(ln.from, { y: "center" }) });
  } else if (t.scroll != null) {
    const top = t.scroll;
    requestAnimationFrame(() => { if (codeShown === t.key && cmView) cmView.scrollDOM.scrollTop = top; });
  }
  cmView.focus();
  codeStatus(t);
  void probeTabGit(t);
  watchCode(t);
}
/** @param {string} key @param {number} [line] */
async function showCodeTab(key, line = 0) {
  const t = codeTabs.find((x) => x.key === key);
  if (!t) return;
  stashShown();
  $("#codepane .codeconflict")?.remove();
  codeShown = key;
  saveCode();
  renderCodeTabs();
  highlightTreeFile(t);
  const body = $("#codebody"), mine = ++showSeq;
  if (!await loadTabContent(t, body, mine) || mine !== showSeq) return;
  if (t.note) { cmShownKey = ""; body.replaceChildren(h("p", { class: "codehint" }, t.note)); codeStatus(t); return; }
  const L = await loadCodeMirror();
  if (mine !== showSeq) return;
  mountEditorView(t, L, line);
}
function stashShown() {
  if (!cmShownKey) return;
  const t = codeTabs.find((x) => x.key === cmShownKey);
  if (t && cmView && t.state) { t.state = cmView.state; t.scroll = cmView.scrollDOM.scrollTop; }
}
/** @param {CodeTab | null | undefined} t */
function tabDocText(t) {
  if (cmView && cmShownKey === t?.key) return cmView.state.doc.toString();
  return t?.state ? t.state.doc.toString() : (t?.saved ?? "");
}
/** @param {CodeTab | null | undefined} t @param {string} [msg] */
function codeStatus(t, msg = "") {
  $("#codestatus").textContent = msg || (t ? statusText(t) : "");
  $("#codestatus").title = t ? `${t.root}/${t.path}` : "";
  $("#codesave").hidden = !t || Boolean(t.note) || Boolean(t.readOnly);
  $("#codesave").disabled = !t?.dirty;
  syncDiffButtons(t);
}
/** @param {CodeTab | null | undefined} t */
function diffStatusLabel(t) {
  if (!t?.diffOn) return "";
  if (!t.deleted && t.diffBase != null && tabDocText(t) === t.diffBase) return "Diff (no changes)";
  return t.diffStaged ? "Diff (staged)" : "Diff";
}
/** @param {CodeTab} t */
function statusText(t) {
  let eol = "";
  if (t.eol === "crlf") eol = "CRLF";
  else if (t.eol) eol = "LF";
  return [t.host !== HOME_HOST ? t.host : "", t.path, t.deleted ? "Deleted" : "", diffStatusLabel(t), eol].filter(Boolean).join(" · ");
}
/** @param {CodeTab | null | undefined} t */
function syncDiffButtons(t) {
  const canDiff = tabCanDiff(t);
  const diffOn = Boolean(t?.diffOn);
  $("#codediff").hidden = !canDiff;
  $("#codediff").disabled = Boolean(t?.deleted);
  $("#codediff").setAttribute("aria-pressed", String(diffOn));
  $("#codediffprev").hidden = $("#codediffnext").hidden = !canDiff || !diffOn;
}
function renderDocOtherCode() {
  $("#docother").replaceChildren(...codeTabs.map((t) => h("div", {
    class: `doctab codetab${t.dirty ? " dirty" : ""}`,
    title: `${t.host !== HOME_HOST ? `${t.host}: ` : ""}${t.root}/${t.path}`,
  },
  h("button", { type: "button", class: "doctabname", onclick: () => {
    if (!canLeaveDoc()) return;
    setPane({ k: "code" });
    void showCodeTab(t.key);
  } }, t.name),
  h("button", { type: "button", class: "doctabx", "aria-label": t.dirty ? "Unsaved; close" : "Close", onclick: () => closeCodeTab(t.key) }, t.dirty ? "●" : "×"))));
}
renderDocOtherCode();
function renderCodeTabs() {
  syncCodeDirty();
  const box = $("#codetabs");
  box.replaceChildren(...codeTabs.map((t) => h("div", { class: `doctab codetab${t.key === codeShown ? " on" : ""}${t.dirty ? " dirty" : ""}`, title: `${t.host !== HOME_HOST ? `${t.host}: ` : ""}${t.root}/${t.path}` },
    h("button", { type: "button", class: "doctabname", onclick: () => void showCodeTab(t.key), onauxclick: (/** @type {MouseEvent} */ e) => { if (e.button === 1) closeCodeTab(t.key); } }, t.name),
    h("button", { type: "button", class: "doctabx", "aria-label": t.dirty ? "Unsaved; close" : "Close", onclick: () => closeCodeTab(t.key) }, t.dirty ? "●" : "×"))));
  renderDocOtherCode();
  const t = codeTabs.find((x) => x.key === codeShown);
  codeStatus(t);
  if (!codeTabs.length) {
    cmShownKey = "";
    clearInterval(codeWatch); codeWatch = 0;
    $("#codepane .codeconflict")?.remove();
    $("#codebody").replaceChildren(h("p", { class: "codehint" }, "Pick a file in the tree on the right."));
    codeStatus(null);
  }
}
/** @param {string} key */
function closeCodeTab(key) {
  const t = codeTabs.find((x) => x.key === key);
  if (!t) return;
  if (t.dirty && !confirmClose(t)) return;
  const i = codeTabs.indexOf(t);
  if (cmShownKey === key) cmShownKey = "";
  codeTabs.splice(i, 1);
  if (codeShown === key) {
    $("#codepane .codeconflict")?.remove();
    codeShown = codeTabs[Math.min(i, codeTabs.length - 1)]?.key || "";
    if (codeShown) { renderCodeTabs(); void showCodeTab(codeShown); } else renderCodeTabs();
  } else renderCodeTabs();
  saveCode();
}
/** @type {Set<string>} */
const armed = new Set();
/** @param {CodeTab} t */
function confirmClose(t) {
  if (armed.has(t.key)) { armed.delete(t.key); return true; }
  armed.add(t.key);
  toast(`${t.name} has unsaved edits: × again to discard them`);
  setTimeout(() => armed.delete(t.key), 3000);
  return false;
}

/** @param {CodeTab} t @param {string} msg @param {number} [ms] */
function flashCodeStatus(t, msg, ms = 1200) {
  if (codeShown !== t.key) return;
  codeStatus(t, msg);
  setTimeout(() => { if (codeShown === t.key) codeStatus(t); }, ms);
}
/** @param {Response} r @returns {Promise<Record<string, unknown>>} */
async function readJsonSafe(r) {
  try {
    const val = /** @type {unknown} */ (await r.json());
    return val && typeof val === "object" ? /** @type {Record<string, unknown>} */ (val) : {};
  } catch { return {}; }
}
/** @param {CodeTab} t @param {string} text @param {boolean} overwrite @returns {Promise<CodeWriteRes | null>} */
async function sendCodeSave(t, text, overwrite) {
  const r = await fetch(`${hostBase(t.host)}/api/code/file`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ root: t.root, path: t.path, text, base: overwrite ? null : t.version, eol: t.eol, bom: t.bom }),
  });
  const d = /** @type {CodeWriteRes & CodeConflictRes} */ (await readJsonSafe(r));
  if (r.status === 409 && d.conflict) { codeConflict(t, d.now); return null; }
  if (!r.ok) throw new Error(d.error || r.statusText);
  return d;
}
/** @param {CodeTab} t @param {string} text @param {CodeWriteRes} d */
function applySaveResult(t, text, d) {
  const liveDoc = cmShownKey === t.key && cmView ? cmView.state.doc.toString() : t.state?.doc.toString();
  Object.assign(t, { version: d.version, saved: text, mtime: d.mtime, size: d.size, conflictVer: null, dirty: liveDoc !== text });
  renderCodeTabs();
  void refreshGit();
  flashCodeStatus(t, t.dirty ? "Saved earlier copy" : "Saved");
}
/** @param {string} key */
function editableTab(key) {
  const t = codeTabs.find((x) => x.key === key);
  return t && !t.note && t.state && !t.readOnly ? t : null;
}
/** @param {CodeTab} t */
function currentTabText(t) {
  if (t.key === cmShownKey && cmView) t.state = cmView.state;
  return t.state?.doc.toString() ?? "";
}
/** @param {string} key @param {boolean} [overwrite] */
async function saveCodeTab(key, overwrite = false) {
  const t = editableTab(key);
  if (!t) return;
  const text = currentTabText(t);
  if (!overwrite && text === t.saved) { flashCodeStatus(t, "No changes"); return; }
  if (codeShown === t.key) codeStatus(t, "Saving…");
  try {
    const d = await sendCodeSave(t, text, overwrite);
    if (d) applySaveResult(t, text, d);
  } catch (e) {
    const msg = errText(e);
    if (codeShown === t.key) codeStatus(t, `Not saved: ${msg}`);
    toast(`${t.name}: not saved (${msg})`);
  }
}
$("#codesave").onclick = () => void saveCodeTab(codeShown);
/** @param {CodeTab} t @param {CodeFileRead | null | undefined} now */
function codeConflict(t, now) {
  Object.assign(t, { mtime: now?.mtime ?? t.mtime, size: now?.size ?? t.size });
  if (codeShown === t.key) codeStatus(t, "Changed on disk");
  const bar = h("div", { class: "codeconflict" },
    h("span", {}, `${t.name} changed on disk since you opened it (an agent's edit?).`),
    h("button", { type: "button", class: "ghost small", onclick: async () => { bar.remove(); t.conflictVer = null; await reloadCodeTab(t, now); } }, "Reload theirs"),
    h("button", { type: "button", class: "primary small", onclick: () => { bar.remove(); void saveCodeTab(t.key, true); } }, "Overwrite with mine"),
    h("button", { type: "button", class: "ghost small", "aria-label": "Dismiss", onclick: () => { t.conflictVer = now?.version ?? t.conflictVer; bar.remove(); } }, "×"));
  $("#codepane .codeconflict")?.remove();
  $("#codebody").before(bar);
}
/** @param {CodeTab} t @param {Extract<CodeFileRead, { big: true } | { binary: true }>} f */
function markTabUneditable(t, f) {
  t.note = f.big ? `${t.path} is too big to edit here now.` : `${t.path} isn't a text file now.`;
  t.state = null; t.dirty = false; t.deleted = false; t.readOnly = false;
  if (cmShownKey === t.key) cmShownKey = "";
  if (codeShown === t.key) void showCodeTab(t.key);
  else renderCodeTabs();
}
/** @param {CodeTab} t @param {boolean} wasReadOnly @returns {Promise<CmStateEffect[]>} */
async function reloadEffects(t, wasReadOnly) {
  if (!wasReadOnly) return [];
  const L = await loadCodeMirror(), c = compartments(L);
  const eff = [c.readOnly.reconfigure(readOnlyExt(L, false))];
  if (t.diffOn) eff.push(c.merge.reconfigure(mergeExt(L, t)));
  return eff;
}
/** @param {CodeTab} t @param {CodeTextFile} f */
async function applyReloadedText(t, f) {
  const wasReadOnly = Boolean(t.readOnly);
  Object.assign(t, { version: f.version, eol: f.eol, bom: Boolean(f.bom), saved: f.text, mtime: f.mtime, size: f.size, conflictVer: null, deleted: false, readOnly: false });
  const live = Boolean(cmShownKey === t.key && cmView);
  const st = live && cmView ? cmView.state : t.state;
  if (!st) return;
  const effects = await reloadEffects(t, wasReadOnly);
  const spec = { changes: { from: 0, to: st.doc.length, insert: f.text }, ...(effects.length ? { effects } : {}) };
  if (live && cmView) {
    const sel = cmView.state.selection.main.head;
    cmView.dispatch(spec);
    cmView.dispatch({ selection: { anchor: Math.min(sel, f.text.length) } });
    t.state = cmView.state;
  } else t.state = st.update(spec).state;
  t.dirty = false;
  renderCodeTabs();
}
/** @param {CodeTab} t @param {CodeFileRead | null} [now] */
async function reloadCodeTab(t, now = null) {
  const f = now?.text != null ? now : await readCodeFile(t);
  if (f.big || f.binary) { markTabUneditable(t, f); return; }
  await applyReloadedText(t, f);
}
const canPollCode = () => S.pane.k === "code" && S.view === "term" && !document.hidden && !codeBusy;
const stillViewingCode = (/** @type {CodeTab} */ t) => S.pane.k === "code" && S.view === "term" && codeShown === t.key;
/** @param {CodeTab} t */
async function fetchUpdatedCodeFile(t) {
  const s = /** @type {CodeFileStat | null} */ (await api("GET", `${hostBase(t.host)}/api/code/stat?${codeQ(t.root, t.path)}`).catch(() => null));
  if (!s || !stillViewingCode(t)) return null;
  if (s.mtime === t.mtime && s.size === t.size) return null;
  const f = await readCodeFile(t).catch(() => null);
  if (!f || codeShown !== t.key) return null;
  if (f.version === t.version || f.version === t.conflictVer) {
    Object.assign(t, { mtime: f.mtime, size: f.size });
    return null;
  }
  return f;
}
/** @param {CodeTab} t */
async function pollCodeTab(t) {
  if (!canPollCode() || codeShown !== t.key || !t.state || t.deleted) return;
  codeBusy = true;
  try {
    const f = await fetchUpdatedCodeFile(t);
    if (!f) return;
    if (t.dirty) { if (!$("#codepane .codeconflict")) codeConflict(t, f); return; }
    await reloadCodeTab(t, f);
    flashCodeStatus(t, "Reloaded: changed on disk", 2000);
  } finally { codeBusy = false; }
}
/** @param {CodeTab} t */
function watchCode(t) {
  clearInterval(codeWatch);
  if (t.deleted) return;
  codeWatch = setInterval(() => void pollCodeTab(t), 2000);
}
$("#codewrap").onclick = async () => {
  codeWrap = !codeWrap;
  writeKey("deck-code-wrap", codeWrap ? "1" : "0");
  $("#codewrap").setAttribute("aria-pressed", String(codeWrap));
  if (!cmView) return;
  const L = await loadCodeMirror(), eff = compartments(L).wrap.reconfigure(codeWrap ? L.view.EditorView.lineWrapping : []);
  cmView.dispatch({ effects: eff });
  for (const t of codeTabs) if (t.state && t.key !== cmShownKey) t.state = t.state.update({ effects: eff }).state;
};
$("#codewrap").setAttribute("aria-pressed", String(codeWrap));
function codeRetheme() {
  if (!cmLib) return;
  void cmLib.then((L) => {
    if (cmView && cmShownKey) cmView.dispatch({ effects: compartments(L).theme.reconfigure(cmTheme(L)) });
  });
}
/** @param {MouseEvent} e */
function quoteCodeSelection(e) {
  if (!closestEl(e.target, ".cm-content")) return;
  const t = codeTabs.find((x) => x.key === codeShown);
  if (!t || !cmView || !cmView.dom.isConnected || cmShownKey !== t.key) return;
  const sel = cmView.state.selection.main;
  if (sel.empty) return;
  const q = cmView.state.sliceDoc(sel.from, sel.to);
  if (q.trim().length < 3) return;
  const a = cmView.state.doc.lineAt(sel.from).number, b = cmView.state.doc.lineAt(sel.to).number;
  const where = `${t.path}, line${a === b ? ` ${a}` : `s ${a}-${b}`}`;
  attachQuote({ id: "quote", kind: "quote", open: false, text: q, title: `${where}: “${q.trim().slice(0, 60)}${q.length > 60 ? "…" : ""}”`, from: where });
}
$("#codebody").addEventListener("pointerup", (e) => setTimeout(() => quoteCodeSelection(e), 0));

/** @type {GitStatus | null} */
let gitState = null;
/** @type {"files" | "git"} */
let gitTab = "files";
let gitReq = 0, gitBusy = false;
/** @type {Map<string, boolean>} */
const tabGitCache = new Map();
/** @param {CodeTab} t */
function tabDir(t) {
  const base = normDir(t.root);
  const i = t.path.lastIndexOf("/");
  return i > 0 ? `${base}/${t.path.slice(0, i)}` : t.root;
}
/** @param {CodeTab | null | undefined} t */
function tabInCurrentRepo(t) {
  if (!t || !gitState?.is_repo || !codeRoot || t.host !== codeRoot.host) return false;
  const tr = normDir(t.root);
  return tr === normDir(codeRoot.root) || tr === normDir(gitState.root);
}
/** @param {CodeTab | null | undefined} t */
function tabCanDiff(t) {
  if (!t || t.note) return false;
  if (t.deleted) return true;
  if (t.canDiff != null) return Boolean(t.canDiff);
  return tabInCurrentRepo(t);
}
/** @param {CodeTab} t @param {boolean} ok */
function setTabCanDiff(t, ok) {
  t.canDiff = ok;
  if (codeShown === t.key) codeStatus(t);
}
/** @param {CodeTab} t @param {string} ck @param {string} dir */
async function fetchTabGitRepo(t, ck, dir) {
  try {
    const st = /** @type {GitStatus} */ (await gitApi("GET", `/api/git/status?root=${encodeURIComponent(dir)}`, null, t.host));
    const ok = Boolean(st?.is_repo);
    tabGitCache.set(ck, ok);
    const oldest = tabGitCache.keys().next().value;
    if (tabGitCache.size > 60 && oldest !== undefined) tabGitCache.delete(oldest);
    setTabCanDiff(t, ok);
  } catch { return; }
}
/** @param {CodeTab} t */
async function probeTabGit(t) {
  if (t.note || t.deleted) return;
  if (tabInCurrentRepo(t)) { if (t.canDiff !== true) setTabCanDiff(t, true); return; }
  const dir = tabDir(t);
  if (!dir) return;
  const ck = `${t.host}|${dir}`;
  const cached = tabGitCache.get(ck);
  if (cached !== undefined) { setTabCanDiff(t, cached); return; }
  await fetchTabGitRepo(t, ck, dir);
}
/** @param {"files" | "git"} which */
function setCodeSidebarTab(which) {
  gitTab = which === "git" ? "git" : "files";
  const isGit = gitTab === "git";
  $("#codetabfiles").classList.toggle("on", !isGit);
  $("#codetabfiles").setAttribute("aria-selected", String(!isGit));
  $("#codetabgit").classList.toggle("on", isGit);
  $("#codetabgit").setAttribute("aria-selected", String(isGit));
  $("#codetreelist").hidden = isGit;
  $("#codegit").hidden = !isGit;
  if (isGit) void refreshGit(true);
}
$("#codetabfiles").onclick = () => setCodeSidebarTab("files");
$("#codetabgit").onclick = () => setCodeSidebarTab("git");
$("#codetabdeck").onclick = () => {
  setPane({ k: "review", shelf: true });
  if ($("#shelf").classList.contains("shut")) $("#shelfhead").click();
};
$("#shelftabfiles").onclick = () => {
  if (!canLeaveDoc()) return;
  setCodeSidebarTab("files");
  setPane({ k: "code" });
};
$("#shelftabgit").onclick = () => {
  if (!canLeaveDoc()) return;
  setCodeSidebarTab("git");
  setPane({ k: "code" });
};

/** @template [T=Record<string, unknown>] @param {string} method @param {string} path @param {unknown} [body] @param {string} [host] @returns {Promise<T>} */
function gitApi(method, path, body = null, host = codeRoot?.host) {
  return api(method, `${hostBase(host)}${path}`, body);
}
/** @param {CodeTab} t @param {number} req */
async function clearTabDiff(t, req) {
  if (t.deleted) return;
  t.diffOn = false;
  t.diffStaged = false;
  await loadCodeMirror();
  if (req !== t.diffReq || !cmCompart.merge) return;
  const eff = cmCompart.merge.reconfigure([]);
  if (cmView && cmShownKey === t.key) cmView.dispatch({ effects: eff });
  else if (t.state) t.state = t.state.update({ effects: eff }).state;
  if (codeShown === t.key) codeStatus(t);
}
/** @param {CodeTab} t @param {CmLib} L @param {boolean} deleted */
function applyMergeEffects(t, L, deleted) {
  const c = compartments(L);
  const effects = [c.merge.reconfigure(mergeExt(L, t))];
  if (deleted) effects.push(c.readOnly.reconfigure(readOnlyExt(L, true)));
  const live = cmView && cmShownKey === t.key ? cmView : null;
  const st = live ? live.state : t.state;
  if (!st) return;
  const clear = deleted && st.doc.length ? { changes: { from: 0, to: st.doc.length, insert: "" } } : {};
  if (live) { live.dispatch({ ...clear, effects }); t.state = live.state; }
  else t.state = st.update({ ...clear, effects }).state;
}
/** @param {CodeTab} t @param {GitDiffRes} d @param {number} req @param {{ staged: boolean; quiet: boolean }} opts */
async function applyDiffResult(t, d, req, { staged, quiet }) {
  Object.assign(t, { diffBase: d.base_text ?? "", diffOn: true, diffStaged: staged, canDiff: true });
  if (d.deleted) Object.assign(t, { deleted: true, readOnly: true, dirty: false, saved: "" });
  const L = await loadCodeMirror();
  if (req !== t.diffReq) return;
  applyMergeEffects(t, L, d.deleted);
  if (d.deleted) renderCodeTabs();
  else if (codeShown === t.key) codeStatus(t);
  if (!quiet && !d.deleted && tabDocText(t) === t.diffBase) toast(`No Git changes for ${t.name}`);
}
/** @param {CodeTab} t @param {boolean} on @param {{ staged?: boolean; quiet?: boolean }} [opts] */
async function applyDiffToTab(t, on, opts = {}) {
  if (t.note) return;
  const req = (t.diffReq = (t.diffReq || 0) + 1);
  if (!on) { await clearTabDiff(t, req); return; }
  const staged = Boolean(opts.staged);
  try {
    const d = /** @type {GitDiffRes} */ (await gitApi("GET", `/api/git/diff?${codeQ(t.root, t.path)}${staged ? "&staged=1" : ""}`, null, t.host));
    if (req === t.diffReq) await applyDiffResult(t, d, req, { staged, quiet: Boolean(opts.quiet) });
  } catch (e) {
    if (req === t.diffReq) toast(`Diff: ${errText(e)}`);
  }
}
$("#codediff").onclick = () => {
  const t = codeTabs.find((x) => x.key === codeShown);
  if (t && !t.deleted) void applyDiffToTab(t, !t.diffOn);
};
for (const [id, dir] of /** @type {const} */ ([["#codediffprev", -1], ["#codediffnext", 1]])) $(id).onclick = async () => {
  if (!cmView || !cmShownKey) return;
  const L = await loadCodeMirror();
  (dir < 0 ? L.merge.goToPreviousChunk : L.merge.goToNextChunk)(cmView);
  cmView.focus();
};

/** @param {string} host @param {string} root @param {string} path @param {GitDiffRes} d */
async function openDeletedDiffTab(host, root, path, d) {
  const key = codeKey(host, root, path);
  let t = codeTabs.find((x) => x.key === key);
  if (!t) {
    t = { key, host, root, path, name: path.split("/").pop() || path, state: null, dirty: false };
    codeTabs.push(t);
  }
  Object.assign(t, { note: null, deleted: true, readOnly: true, dirty: false, saved: "", diffOn: true, diffStaged: Boolean(d.staged), diffBase: d.base_text ?? "", canDiff: true });
  t.state = await makeState(t, "");
  saveCode();
  await showCodeTab(key);
}
/** @param {string} host @param {string} root @param {string} path @param {boolean} staged */
async function tryOpenDeletedDiff(host, root, path, staged) {
  const d = /** @type {GitDiffRes} */ (await gitApi("GET", `/api/git/diff?${codeQ(root, path)}${staged ? "&staged=1" : ""}`, null, host));
  if (!d.deleted) return false;
  await openDeletedDiffTab(host, root, path, d);
  return true;
}
/** @param {string} host @param {string} root @param {string} path @param {boolean} staged */
async function openNormalDiffFile(host, root, path, staged) {
  await openCodeFile(host, root, path);
  const t = codeTabs.find((x) => x.key === codeKey(host, root, path));
  if (!t) return;
  if (!t.state && !t.note) {
    try { await tryOpenDeletedDiff(host, root, path, staged); } catch { return; }
    return;
  }
  if (!t.note) await applyDiffToTab(t, true, { staged, quiet: true });
}
/** @param {string} path @param {{ staged?: boolean; deleted?: boolean }} [opts] */
async function openGitDiffFile(path, opts = {}) {
  if (!codeRoot || !gitState?.is_repo) return;
  const root = gitState.root || codeRoot.root, host = codeRoot.host, staged = Boolean(opts.staged);
  if (opts.deleted) {
    try { if (await tryOpenDeletedDiff(host, root, path, staged)) return; }
    catch (e) { toast(`Diff: ${errText(e)}`); return; }
  }
  await openNormalDiffFile(host, root, path, staged);
}

/** @param {GitStatus} st */
function syncTabAfterGit(st) {
  const cur = codeTabs.find((x) => x.key === codeShown);
  if (cur) {
    if (tabInCurrentRepo(cur)) cur.canDiff = true;
    else if (cur.canDiff == null) void probeTabGit(cur);
    codeStatus(cur);
    if (cur.diffOn && tabCanDiff(cur)) void applyDiffToTab(cur, true, { staged: Boolean(cur.diffStaged), quiet: true });
  }
  if (st.is_repo && gitTab === "git") void refreshCheckpoints();
}
async function refreshGit(force = false) {
  if (S.pane.k !== "code" || !codeRoot) return;
  if (gitBusy && !force) return;
  const mine = ++gitReq;
  gitBusy = true;
  try {
    const st = /** @type {GitStatus} */ (await gitApi("GET", `/api/git/status?root=${encodeURIComponent(codeRoot.root)}`, null, codeRoot.host));
    if (mine !== gitReq) return;
    gitState = st;
    renderGitPanel();
    syncTabAfterGit(st);
  } catch {
    if (mine === gitReq) { gitState = null; renderGitPanel(); }
  } finally {
    gitBusy = false;
  }
}

/** @param {GitStatus} st */
function applyGitActionStatus(st) {
  gitState = st;
  renderGitPanel();
  const cur = codeTabs.find((x) => x.key === codeShown);
  if (cur?.diffOn && tabCanDiff(cur)) void applyDiffToTab(cur, true, { staged: Boolean(cur.diffStaged), quiet: true });
}
/** @template {GitActionRes} T @param {() => Promise<T>} fn @param {string} [okMsg] @returns {Promise<T | null>} */
async function gitAction(fn, okMsg = "") {
  if (!gitState?.is_repo || !codeRoot) return null;
  try {
    const res = await fn();
    if (res?.status) applyGitActionStatus(res.status);
    else await refreshGit(true);
    if (okMsg) toast(okMsg);
    return res;
  } catch (e) {
    toast(errText(e) || "Git action failed");
    return null;
  }
}

/** @param {GitRepoStatus} st */
function renderGitHeader(st) {
  const ab = [st.ahead ? `↑${st.ahead}` : "", st.behind ? `↓${st.behind}` : ""].filter(Boolean).join(" ");
  $("#gitprbtn").hidden = !st.has_gh;
  $("#githead").replaceChildren(
    h("div", { class: "gitbranchrow" },
      h("span", { class: "gitbranch", title: st.upstream || st.branch }, st.branch || "HEAD"),
      st.worktree ? h("span", { class: "gittag", title: "Linked Git worktree" }, "WT") : null,
      ab ? h("span", { class: "gitab", title: `${st.ahead} ahead, ${st.behind} behind` }, ab) : null,
      st.public_hint ? h("span", { class: "gittag warn", title: "Public repository" }, "PUB") : null));
}
/** @param {GitFileEntry} f @param {boolean} isStaged @param {string} repoRoot */
function gitFileRow(f, isStaged, repoRoot) {
  const unstagedCh = f.untracked ? "U" : f.worktree;
  const codeCh = isStaged ? f.index : unstagedCh;
  const acts = isStaged
    ? [h("button", { type: "button", class: "gitact", title: "Unstage file", "aria-label": `Unstage ${f.path}`,
      onclick: (/** @type {MouseEvent} */ e) => { e.stopPropagation(); void gitAction(() => gitApi("POST", "/api/git/unstage", { root: repoRoot, paths: [f.path] })); } }, "−")]
    : [
      h("button", { type: "button", class: "gitact", title: "Stage file", "aria-label": `Stage ${f.path}`,
        onclick: (/** @type {MouseEvent} */ e) => { e.stopPropagation(); void gitAction(() => gitApi("POST", "/api/git/stage", { root: repoRoot, paths: [f.path] })); } }, "+"),
      h("button", { type: "button", class: "gitact danger", title: "Discard changes (click twice)", "aria-label": `Discard ${f.path}`,
        onclick: (/** @type {MouseEvent} */ e) => {
          e.stopPropagation();
          if (!(e.currentTarget instanceof HTMLElement) || !confirmTwice(e.currentTarget, "Discard?")) return;
          void gitAction(async () => {
            const r = /** @type {GitStatus} */ (await gitApi("POST", "/api/git/discard", { root: repoRoot, paths: [f.path] }));
            const openTab = codeTabs.find((x) => x.host === codeRoot?.host && fullCodePath(x.root, x.path) === fullCodePath(repoRoot, f.path));
            if (openTab) await reloadCodeTab(openTab).catch(() => null);
            return /** @type {GitActionRes} */ ({ status: r });
          }, `Discarded ${f.path}`);
        } }, "↩"),
    ];
  return h("div", { class: "gitrow", title: f.orig_path ? `${f.orig_path} → ${f.path}` : f.path,
    onclick: () => void openGitDiffFile(f.path, { staged: isStaged, deleted: codeCh === "D" }) },
    h("span", { class: `gitst st-${codeCh.toLowerCase()}` }, codeCh),
    h("span", { class: "gitpath" }, f.path),
    h("span", { class: "gitacts" }, ...acts));
}
/** @param {{ title: string; btnLabel: string; files: GitFileEntry[]; isStaged: boolean; repoRoot: string; onAll: () => void }} sec */
function gitSection({ title, btnLabel, files, isStaged, repoRoot, onAll }) {
  return h("div", { class: "gitsec" },
    h("div", { class: "gitsechd" }, h("span", {}, `${title} (${files.length})`),
      h("button", { type: "button", class: "ghost small", onclick: onAll }, btnLabel)),
    ...files.map((f) => gitFileRow(f, isStaged, repoRoot)));
}
function renderGitPanel() {
  const head = $("#githead"), box = $("#gitcommitbox"), list = $("#gitfiles"), checks = $("#gitchecks");
  const badge = $("#gitbadge"), count = gitState?.is_repo ? gitState.files.length : 0;
  badge.textContent = String(count);
  badge.hidden = !count;
  if (!gitState?.is_repo) {
    head.replaceChildren(h("p", { class: "codehint" }, codeRoot ? "Not a Git repository." : "Open a session folder to inspect Git."));
    box.hidden = true; checks.hidden = true; list.replaceChildren();
    return;
  }
  const st = gitState;
  box.hidden = false; checks.hidden = false;
  renderGitHeader(st);
  const staged = st.files.filter((f) => f.staged);
  const unstaged = st.files.filter((f) => f.unstaged || f.untracked);
  const sections = [];
  if (staged.length) sections.push(gitSection({ title: "Staged", btnLabel: "Unstage all", files: staged, isStaged: true, repoRoot: st.root,
    onAll: () => void gitAction(() => gitApi("POST", "/api/git/unstage", { root: st.root, all: true })) }));
  if (unstaged.length) sections.push(gitSection({ title: "Changes", btnLabel: "Stage all", files: unstaged, isStaged: false, repoRoot: st.root,
    onAll: () => void gitAction(() => gitApi("POST", "/api/git/stage", { root: st.root, all: true })) }));
  if (!sections.length) sections.push(h("p", { class: "codehint" }, "Working tree clean."));
  list.replaceChildren(...sections);
}

$("#gitcommitbtn").onclick = async () => {
  const msg = $("#gitmsg").value.trim();
  if (!msg) { toast("Enter a commit message first"); return; }
  if (!gitState?.is_repo) return;
  const st = gitState;
  const hasStaged = st.files.some((f) => f.staged);
  const res = await gitAction(() => /** @type {Promise<GitCommitRes>} */ (gitApi("POST", "/api/git/commit", { root: st.root, message: msg, stage_all: !hasStaged })));
  if (res) {
    $("#gitmsg").value = "";
    toast(`Committed ${res.oid || ""}`.trim());
    void refreshGit(true);
  }
};
$("#gitpullbtn").onclick = async () => {
  if (!gitState?.is_repo) return;
  const st = gitState;
  const res = await gitAction(() => /** @type {Promise<GitPullRes>} */ (gitApi("POST", "/api/git/pull", { root: st.root })));
  if (res) toast(res.output || "Pulled");
};
let armedPublicPush = 0;
$("#gitpushbtn").onclick = async () => {
  if (!gitState?.is_repo) return;
  const st = gitState;
  const confirmPublic = Date.now() < armedPublicPush;
  const res = await gitAction(() => /** @type {Promise<GitPushRes>} */ (gitApi("POST", "/api/git/push", { root: st.root, set_upstream: !st.upstream, confirm_public: confirmPublic })));
  if (!res) return;
  if (res.needs_confirm) {
    armedPublicPush = Date.now() + 8000;
    toast(`${res.message || "Public repository."} Click Push again within 8s to confirm.`);
    return;
  }
  armedPublicPush = 0;
  toast(res.output || "Pushed");
};
$("#gitprbtn").onclick = () => {
  if (!gitState?.is_repo) return;
  $("#gitprtitle").value = "";
  $("#gitprbase").value = "";
  $("#gitprbody").value = "";
  $("#gitprdraft").checked = false;
  $("#gitprerr").textContent = "";
  $("#gitpr").showModal();
  $("#gitprtitle").focus();
};
$("#gitprcancel").onclick = () => $("#gitpr").close();
$("#gitprform").onsubmit = async (e) => {
  e.preventDefault();
  if (!gitState?.is_repo) return;
  $("#gitprerr").textContent = "";
  try {
    const res = /** @type {GitPrRes} */ (await gitApi("POST", "/api/git/pr", {
      root: gitState.root,
      title: $("#gitprtitle").value.trim(),
      base: $("#gitprbase").value.trim(),
      body: $("#gitprbody").value.trim(),
      draft: $("#gitprdraft").checked,
    }));
    $("#gitpr").close();
    toast(res.url ? `PR created: ${res.url}` : "Pull request created");
    if (res.url) window.open(res.url, "_blank", "noopener");
  } catch (err) {
    $("#gitprerr").textContent = errText(err) || "PR creation failed";
  }
};

/** @param {GitCheckpoint} cp @param {string} repoRoot @param {string} host */
function checkpointRow(cp, repoRoot, host) {
  const when = cp.ts ? new Date(cp.ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "";
  return h("div", { class: "gitcprow", title: cp.ref },
    h("span", { class: "gitcplbl" }, `T${cp.turn}${cp.label ? ` · ${cp.label}` : ""}${when ? ` (${when})` : ""}`),
    h("button", { type: "button", class: "ghost small", onclick: async (/** @type {MouseEvent} */ e) => {
      if (!(e.currentTarget instanceof HTMLElement) || !confirmTwice(e.currentTarget, "Restore?")) return;
      const r = await gitAction(() => /** @type {Promise<GitRestoreRes>} */ (gitApi("POST", "/api/git/checkpoints/restore", { root: repoRoot, ref: cp.ref })), `Restored checkpoint T${cp.turn}`);
      if (!r) return;
      const gRoot = normDir(repoRoot);
      for (const t of codeTabs) {
        if (t.host === host && !t.dirty && (normDir(t.root) === gRoot || normDir(t.root).startsWith(`${gRoot}/`))) {
          await reloadCodeTab(t).catch(() => null);
        }
      }
      void refreshCheckpoints();
    } }, "Restore"));
}
async function refreshCheckpoints() {
  if (!gitState?.is_repo || !codeRoot) return;
  const repoRoot = gitState.root, host = codeRoot.host;
  try {
    const res = /** @type {GitCheckpointsRes} */ (await gitApi("GET", `/api/git/checkpoints?root=${encodeURIComponent(repoRoot)}`, null, host));
    const items = res.checkpoints || [];
    $("#gitcheckcount").textContent = String(items.length);
    const list = $("#gitchecklist");
    if (!items.length) { list.replaceChildren(h("p", { class: "codehint" }, "No checkpoints yet.")); return; }
    list.replaceChildren(...items.map((cp) => checkpointRow(cp, repoRoot, host)));
  } catch { return; }
}
$("#gitsnapbtn").onclick = async (e) => {
  e.preventDefault(); e.stopPropagation();
  if (!gitState?.is_repo) return;
  const st = gitState;
  const sess = (S.attached || "manual").split("/").pop();
  const res = await gitAction(() => gitApi("POST", "/api/git/checkpoints", { root: st.root, session: sess, label: "manual" }), "Checkpoint saved");
  if (res) { $("#gitchecks").open = true; void refreshCheckpoints(); }
};
$("#gitchecks").addEventListener("toggle", () => { if ($("#gitchecks").open) void refreshCheckpoints(); });

export { codeDirty, codeFollow, codeRetheme, codeShown, codeTabs, enterCode, leaveCode, openCodeFile, refreshGit, setCode };
