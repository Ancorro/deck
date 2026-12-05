// ---- Code (PC): the chat on the left, a code editor on the right, and a file tree in the shelf's place ----
import {
  $, HOME_HOST, api, attached, boardOn, chat2On, codeOn, confirmTwice, coreHooks, fit, h, hostBase, hostOf,
  pluginsOn, reviewOn, sessions, setCodeOn, shownTheme, toast, view,
} from "./01-core.js";
import { screenOn, setBoard, setScreen, syncSplit } from "./02-prefs.js";
import { attachQuote } from "./09-composer.js";
import { setReview, setWeb, webOn } from "./11-review.js";
import { hostList } from "./13-settings.js";
import { setPlugins } from "./13-plugins.js";

let codeRoot = null, codePinned = false;
const codeOpen = new Map();
let codeTabs = [];
let codeShown = "", cmShownKey = "";
let cmLib = null, cmView = null, cmLangs = new Map();
try {
  const s = JSON.parse(localStorage.getItem("deck-code") || "null");
  if (s?.tabs) codeTabs = s.tabs.map((t) => ({ ...t, state: null, dirty: false }));
  if (s?.shown) codeShown = s.shown;
  if (s?.root && s.pinned) { codeRoot = s.root; codePinned = true; }
} catch { /* none */ }
const codeKey = (host, root, path) => `${host}|${root}|${path}`;
const codeQ = (root, path) => `root=${encodeURIComponent(root)}&path=${encodeURIComponent(path)}`;
function saveCode() {
  try {
    localStorage.setItem("deck-code", JSON.stringify({ on: codeOn, shown: codeShown, pinned: codePinned, root: codePinned ? codeRoot : null,
      tabs: codeTabs.filter((t) => !t.deleted).map(({ key, host, root, path, name }) => ({ key, host, root, path, name })) }));
  } catch { /* fine */ }
}
const codeDirty = () => codeTabs.some((t) => t.dirty);
window.addEventListener("beforeunload", (e) => { if (codeDirty()) { e.preventDefault(); e.returnValue = ""; } });

function setCode(on) {
  setCodeOn(on);
  if (on && webOn) setWeb(false);
  if (on && reviewOn) setReview(false);
  if (on && pluginsOn) setPlugins(false);
  if (on && screenOn) { setScreen(false); window.deckScreen?.onShow("term"); }
  if (on && boardOn) setBoard(false);
  if (on && chat2On) coreHooks.setChat2?.(false, "", { suspend: true });
  syncSplit();
  $("#app").classList.toggle("coding", on);
  $("#codepane").hidden = !on;
  $("#codetree").hidden = !on;
  saveCode();
  if (on) { codeFollow(); renderCodeTabs(); if (codeShown) showCodeTab(codeShown); refreshGit(); }
  else { clearInterval(codeWatch); codeWatch = 0; }
  fit?.fit();
}

// ---- the tree ----
let codeTreeFor = null;
function codeFollow(force = false) {
  if (!codeOn) return;
  if (!codePinned || force) {
    const s = attached && sessions.find((x) => x.name === attached);
    if (s?.folder && (force || s.host !== codeRoot?.host || s.folder !== codeRoot?.root)) {
      codeRoot = { host: s.host || HOME_HOST, root: s.folder }; codePinned = false;
      saveCode();
    }
  }
  if (force || codeTreeFor !== (codeRoot ? `${codeRoot.host}|${codeRoot.root}` : "")) {
    renderCodeTree();
    refreshGit();
  }
}
const codeFolders = new Map();
async function codeList(path, host = codeRoot.host, root = codeRoot.root) {
  const r = await api("GET", `${hostBase(host)}/api/code/list?${codeQ(root, path)}`);
  const k = `${host}|${root}|${path}`;
  codeFolders.delete(k);
  codeFolders.set(k, r);
  if (codeFolders.size > 50) codeFolders.delete(codeFolders.keys().next().value);
  return r;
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
  head.value = host === HOME_HOST ? root : `${host}: ${root}`;
  head.title = head.value;
  requestAnimationFrame(() => { if (document.activeElement !== head) head.scrollLeft = head.scrollWidth; }); // a long path shows its end
  if (!codeOpen.has(rootKey)) codeOpen.set(rootKey, new Set([""]));
  const open = codeOpen.get(rootKey);
  if (fresh) for (const k of [...codeFolders.keys()]) if (k.startsWith(`${rootKey}|`)) codeFolders.delete(k);
  const shownPath = codeTabs.find((t) => t.key === codeShown)?.path;
  const rows = async (path, depth) => {
    let r = codeFolders.get(`${rootKey}|${path}`);
    if (!r) try { r = await codeList(path, host, root); } catch (e) { return [h("div", { class: "codenone", style: `--depth:${depth}` }, e.message)]; }
    const out = [];
    for (const e of r.entries) {
      const p = path ? `${path}/${e.name}` : e.name;
      if (e.dir) {
        const isOpen = open.has(p);
        out.push(h("button", { type: "button", class: `coderow codedir${e.heavy ? " heavy" : ""}${isOpen ? " open" : ""}`, style: `--depth:${depth}`,
          title: p, onclick: () => { if (open.has(p)) open.delete(p); else open.add(p); renderCodeTree(); } },
          h("span", { class: "codechev", "aria-hidden": "true" }, isOpen ? "▾" : "▸"), h("span", { class: "codename" }, e.name)));
        if (isOpen) out.push(...await rows(p, depth + 1));
      } else {
        out.push(h("button", { type: "button", class: `coderow codefile${p === shownPath ? " on" : ""}`, style: `--depth:${depth}`,
          title: `${p}${e.size != null ? ` (${fmtSize(e.size)})` : ""}`, "data-path": p, onclick: () => openCodeFile(host, root, p) },
          h("span", { class: "codechev", "aria-hidden": "true" }), h("span", { class: "codename" }, e.name)));
      }
    }
    if (r.more) out.push(h("div", { class: "codenone", style: `--depth:${depth}` }, `${r.more} more not shown`));
    if (!r.entries.length && !path) out.push(h("div", { class: "codenone" }, "Empty folder"));
    return out;
  };
  const mine = (renderCodeTree.n = (renderCodeTree.n || 0) + 1);
  const list = await rows("", 0);
  if (mine !== renderCodeTree.n) return;
  const keep = box.scrollTop;
  box.replaceChildren(...list);
  box.scrollTop = keep;
}
const normDir = (p) => String(p || "").replace(/\\/g, "/").replace(/\/+$/, "");
const fullCodePath = (root, rel) => `${normDir(root)}/${String(rel || "").replace(/^\/+/, "")}`;
const fmtSize = (n) => n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(1)} KB` : `${(n / 1048576).toFixed(1)} MB`;
$("#codetreeform").onsubmit = (e) => {
  e.preventDefault();
  const v = $("#codetreepath").value.trim();
  if (!v) { codePinned = false; codeRoot = null; codeFollow(true); saveCode(); return; }
  const m = v.match(/^([\w.-]+):\s+(.+)$/);
  const host = m && hostList.some((x) => x.name === m[1]) ? m[1] : codeRoot?.host || hostOf(attached || "") || HOME_HOST;
  codeRoot = { host, root: (m && hostList.some((x) => x.name === m[1]) ? m[2] : v).replace(/\\/g, "/") };
  codePinned = true;
  tabGitCache.clear();
  saveCode();
  renderCodeTree(true);
  refreshGit(true);
};
$("#codetreepath").addEventListener("blur", (e) => { e.target.scrollLeft = e.target.scrollWidth; });
if (typeof ResizeObserver === "function") new ResizeObserver(() => {
  const p = $("#codetreepath");
  if (document.activeElement !== p) p.scrollLeft = p.scrollWidth;
}).observe($("#codetreepath"));
$("#codetreereload").onclick = () => { tabGitCache.clear(); renderCodeTree(true); refreshGit(true); };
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
  renderCodeTree();
  refreshGit(true);
};

// ---- the editor ----
function loadCodeMirror() {
  cmLib ||= Promise.all(["@codemirror/state", "@codemirror/view", "@codemirror/commands", "@codemirror/language",
    "@codemirror/search", "@codemirror/autocomplete", "@codemirror/merge", "@lezer/highlight"].map((m) => import(m)))
    .then(([state, view, commands, language, search, autocomplete, merge, highlight]) => ({ state, view, commands, language, search, autocomplete, merge, highlight }))
    .catch((e) => { cmLib = null; throw e; });
  return cmLib;
}
const LEGACY = (mode, name) => async (L) => L.language.StreamLanguage.define((await import(`@codemirror/legacy-modes/mode/${mode}`))[name]);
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
async function langFor(name, L) {
  const hit = CODE_LANGS.find(([re]) => re.test(name));
  if (!hit) return [];
  const key = String(hit[0]);
  if (!cmLangs.has(key)) cmLangs.set(key, hit[1](L).catch(() => { cmLangs.delete(key); return []; }));
  return cmLangs.get(key);
}
function cmTheme(L) {
  const dark = shownTheme() !== "light";
  const t = L.highlight.tags;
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

const cmCompart = { theme: null, lang: null, wrap: null, merge: null, readOnly: null };
let codeWrap = false;
try { codeWrap = localStorage.getItem("deck-code-wrap") === "1"; } catch { /* off */ }
function readOnlyExt(L, ro) {
  return ro ? [L.state.EditorState.readOnly.of(true), L.view.EditorView.editable.of(false)] : [];
}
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
async function makeState(t, text) {
  const L = await loadCodeMirror();
  const { EditorState, Compartment } = L.state, { EditorView, keymap, lineNumbers, highlightActiveLine, highlightActiveLineGutter,
    drawSelection, highlightSpecialChars, rectangularSelection, crosshairCursor, dropCursor } = L.view;
  cmCompart.theme ||= new Compartment(); cmCompart.lang ||= new Compartment(); cmCompart.wrap ||= new Compartment();
  cmCompart.merge ||= new Compartment(); cmCompart.readOnly ||= new Compartment();
  return EditorState.create({ doc: text, extensions: [
    lineNumbers(), highlightActiveLineGutter(), highlightSpecialChars(), L.commands.history(), L.language.foldGutter(),
    drawSelection(), dropCursor(), EditorState.allowMultipleSelections.of(true), L.language.indentOnInput(),
    L.language.bracketMatching(), L.autocomplete.closeBrackets(), rectangularSelection(), crosshairCursor(),
    highlightActiveLine(), L.search.highlightSelectionMatches(), L.language.indentUnit.of(guessIndent(text)),
    keymap.of([{ key: "Mod-s", preventDefault: true, run: () => { saveCodeTab(t.key); return true; } },
      ...L.autocomplete.closeBracketsKeymap, ...L.commands.defaultKeymap, ...L.search.searchKeymap, ...L.commands.historyKeymap,
      ...L.language.foldKeymap, L.commands.indentWithTab]),
    cmCompart.theme.of(cmTheme(L)), cmCompart.lang.of(await langFor(t.name, L)), cmCompart.wrap.of(codeWrap ? EditorView.lineWrapping : []),
    cmCompart.readOnly.of(readOnlyExt(L, !!t.readOnly)),
    cmCompart.merge.of(mergeExt(L, t)),
    EditorView.updateListener.of((u) => { if (u.docChanged) markDirty(t); }),
  ] });
}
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
function markDirty(t) {
  const dirty = t.state && cmView && cmShownKey === t.key ? cmView.state.doc.toString() !== t.saved : t.dirty;
  if (dirty === t.dirty) return;
  t.dirty = dirty;
  renderCodeTabs();
}

async function openCodeFile(host, root, path, line = 0) {
  const key = codeKey(host, root, path);
  const existing = codeTabs.find((t) => t.key === key);
  if (!existing) {
    codeTabs.push({ key, host, root, path, name: path.split("/").pop(), state: null, dirty: false });
    saveCode();
  } else if (existing.deleted) {
    Object.assign(existing, { state: null, deleted: false, readOnly: false, note: null });
    if (cmShownKey === key) cmShownKey = "";
  }
  await showCodeTab(key, line);
}
async function readCodeFile(t) {
  return api("GET", `${hostBase(t.host)}/api/code/file?${codeQ(t.root, t.path)}`);
}
async function showCodeTab(key, line = 0) {
  const t = codeTabs.find((x) => x.key === key);
  if (!t) return;
  stashShown();
  $("#codepane .codeconflict")?.remove();
  codeShown = key;
  saveCode();
  renderCodeTabs();
  for (const el of document.querySelectorAll("#codetreelist .codefile")) el.classList.toggle("on", t.host === codeRoot?.host && t.root === codeRoot?.root && el.dataset.path === t.path);
  const body = $("#codebody"), mine = (showCodeTab.n = (showCodeTab.n || 0) + 1);
  if (!t.state && !t.note) {
    cmShownKey = "";
    body.replaceChildren(h("p", { class: "codehint" }, "Opening…"));
    try {
      const f = await readCodeFile(t);
      if (mine !== showCodeTab.n) return;
      if (f.big || f.binary) {
        t.note = f.big ? `${t.path} is ${fmtSize(f.size)}: too big to edit here (2 MB at most).` : `${t.path} isn't a text file.`;
      } else {
        Object.assign(t, { version: f.version, eol: f.eol, bom: !!f.bom, saved: f.text, mtime: f.mtime, size: f.size });
        t.state = await makeState(t, f.text);
      }
    } catch (e) {
      if (mine !== showCodeTab.n) return;
      cmShownKey = "";
      body.replaceChildren(h("p", { class: "codehint" }, `Couldn't open ${t.path}: ${e.message}`));
      return;
    }
  }
  if (mine !== showCodeTab.n) return;
  if (t.note) { cmShownKey = ""; body.replaceChildren(h("p", { class: "codehint" }, t.note)); codeStatus(t); return; }
  const L = await loadCodeMirror();
  if (mine !== showCodeTab.n) return;
  if (!cmView) cmView = new L.view.EditorView({ state: t.state });
  else cmView.setState(t.state);
  cmShownKey = t.key;
  cmView.dispatch({ effects: cmCompart.theme.reconfigure(cmTheme(L)) });
  body.replaceChildren(cmView.dom);
  if (line > 0) {
    const ln = cmView.state.doc.line(Math.min(line, cmView.state.doc.lines));
    cmView.dispatch({ selection: { anchor: ln.from }, effects: L.view.EditorView.scrollIntoView(ln.from, { y: "center" }) });
  } else if (t.scroll != null) requestAnimationFrame(() => { if (codeShown === key) cmView.scrollDOM.scrollTop = t.scroll; });
  cmView.focus();
  codeStatus(t);
  probeTabGit(t);
  watchCode(t);
}
// Stash cmView state strictly into cmShownKey (never codeShown, which may point to a different closing/opening tab).
function stashShown() {
  if (!cmShownKey) return;
  const t = codeTabs.find((x) => x.key === cmShownKey);
  if (t && cmView && t.state) { t.state = cmView.state; t.scroll = cmView.scrollDOM.scrollTop; }
}
function tabDocText(t) {
  if (cmView && cmShownKey === t?.key) return cmView.state.doc.toString();
  return t?.state ? t.state.doc.toString() : (t?.saved ?? "");
}
function codeStatus(t, msg = "") {
  const noDiff = Boolean(t?.diffOn && !t.deleted && t.diffBase != null && tabDocText(t) === t.diffBase);
  const diffLbl = t?.diffOn ? (noDiff ? "Diff (no changes)" : t.diffStaged ? "Diff (staged)" : "Diff") : "";
  const parts = t ? [t.host !== HOME_HOST ? t.host : "", t.path, t.deleted ? "Deleted" : "", diffLbl, t.eol === "crlf" ? "CRLF" : t.eol ? "LF" : ""].filter(Boolean) : [];
  $("#codestatus").textContent = msg || parts.join(" · ");
  $("#codestatus").title = t ? `${t.root}/${t.path}` : "";
  $("#codesave").hidden = !t || !!t.note || !!t.readOnly;
  $("#codesave").disabled = !t?.dirty;
  const canDiff = tabCanDiff(t);
  $("#codediff").hidden = !canDiff;
  $("#codediff").disabled = Boolean(t?.deleted);
  $("#codediff").setAttribute("aria-pressed", String(Boolean(t?.diffOn)));
  $("#codediffprev").hidden = $("#codediffnext").hidden = !canDiff || !t?.diffOn;
}
function renderCodeTabs() {
  const box = $("#codetabs");
  box.replaceChildren(...codeTabs.map((t) => h("div", { class: `doctab codetab${t.key === codeShown ? " on" : ""}${t.dirty ? " dirty" : ""}`, title: `${t.host !== HOME_HOST ? `${t.host}: ` : ""}${t.root}/${t.path}` },
    h("button", { type: "button", class: "doctabname", onclick: () => showCodeTab(t.key), onauxclick: (e) => { if (e.button === 1) closeCodeTab(t.key); } }, t.name),
    h("button", { type: "button", class: "doctabx", "aria-label": t.dirty ? "Unsaved; close" : "Close", onclick: () => closeCodeTab(t.key) }, t.dirty ? "●" : "×"))));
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
    if (codeShown) { renderCodeTabs(); showCodeTab(codeShown); } else renderCodeTabs();
  } else renderCodeTabs();
  saveCode();
}
const armed = new Set();
function confirmClose(t) {
  if (armed.has(t.key)) { armed.delete(t.key); return true; }
  armed.add(t.key);
  toast(`${t.name} has unsaved edits: × again to discard them`);
  setTimeout(() => armed.delete(t.key), 3000);
  return false;
}

async function saveCodeTab(key, overwrite = false) {
  const t = codeTabs.find((x) => x.key === key);
  if (!t || t.note || !t.state || t.readOnly) return;
  if (t.key === cmShownKey && cmView) t.state = cmView.state;
  const text = t.state.doc.toString();
  if (!overwrite && text === t.saved) { if (codeShown === t.key) { codeStatus(t, "No changes"); setTimeout(() => { if (codeShown === t.key) codeStatus(t); }, 1200); } return; }
  if (codeShown === t.key) codeStatus(t, "Saving…");
  try {
    const r = await fetch(`${hostBase(t.host)}/api/code/file`, { method: "PUT", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ root: t.root, path: t.path, text, base: overwrite ? null : t.version, eol: t.eol, bom: t.bom }) });
    const d = await r.json().catch(() => ({}));
    if (r.status === 409 && d.conflict) return codeConflict(t, d.now);
    if (!r.ok) throw new Error(d.error || r.statusText);
    const liveDoc = cmShownKey === t.key && cmView ? cmView.state.doc.toString() : t.state.doc.toString();
    Object.assign(t, { version: d.version, saved: text, mtime: d.mtime, size: d.size, conflictVer: null, dirty: liveDoc !== text });
    renderCodeTabs();
    refreshGit();
    if (codeShown === t.key) {
      codeStatus(t, t.dirty ? "Saved earlier copy" : "Saved");
      setTimeout(() => { if (codeShown === t.key) codeStatus(t); }, 1200);
    }
  } catch (e) {
    if (codeShown === t.key) codeStatus(t, `Not saved: ${e.message}`);
    toast(`${t.name}: not saved (${e.message})`);
  }
}
$("#codesave").onclick = () => saveCodeTab(codeShown);
function codeConflict(t, now) {
  Object.assign(t, { mtime: now?.mtime ?? t.mtime, size: now?.size ?? t.size });
  if (codeShown === t.key) codeStatus(t, "Changed on disk");
  const bar = h("div", { class: "codeconflict" },
    h("span", {}, `${t.name} changed on disk since you opened it (an agent's edit?).`),
    h("button", { type: "button", class: "ghost small", onclick: async () => { bar.remove(); t.conflictVer = null; await reloadCodeTab(t, now); } }, "Reload theirs"),
    h("button", { type: "button", class: "primary small", onclick: () => { bar.remove(); saveCodeTab(t.key, true); } }, "Overwrite with mine"),
    h("button", { type: "button", class: "ghost small", "aria-label": "Dismiss", onclick: () => { t.conflictVer = now?.version ?? t.conflictVer; bar.remove(); } }, "×"));
  $("#codepane .codeconflict")?.remove();
  $("#codebody").before(bar);
}
async function reloadCodeTab(t, now = null) {
  const f = now?.text != null ? now : await readCodeFile(t);
  if (f.big || f.binary) {
    t.note = f.big ? `${t.path} is too big to edit here now.` : `${t.path} isn't a text file now.`;
    t.state = null; t.dirty = false; t.deleted = false; t.readOnly = false;
    if (cmShownKey === t.key) cmShownKey = "";
    if (codeShown === t.key) showCodeTab(t.key);
    else renderCodeTabs();
    return;
  }
  const wasReadOnly = !!t.readOnly;
  Object.assign(t, { version: f.version, eol: f.eol, bom: !!f.bom, saved: f.text, mtime: f.mtime, size: f.size, conflictVer: null, deleted: false, readOnly: false });
  const live = cmShownKey === t.key && cmView;
  const st = live ? cmView.state : t.state;
  if (!st) return;
  const effects = [];
  if (wasReadOnly) {
    const L = await loadCodeMirror();
    effects.push(cmCompart.readOnly.reconfigure(readOnlyExt(L, false)));
    if (t.diffOn) effects.push(cmCompart.merge.reconfigure(mergeExt(L, t)));
  }
  const tr = st.update({ changes: { from: 0, to: st.doc.length, insert: f.text }, ...(effects.length ? { effects } : {}) });
  if (live) { const sel = cmView.state.selection.main.head; cmView.dispatch(tr); cmView.dispatch({ selection: { anchor: Math.min(sel, f.text.length) } }); t.state = cmView.state; }
  else t.state = tr.state;
  t.dirty = false;
  renderCodeTabs();
}
let codeWatch = 0, codeBusy = false;
function watchCode(t) {
  clearInterval(codeWatch);
  if (t.deleted) return;
  codeWatch = setInterval(async () => {
    if (!codeOn || view !== "term" || codeShown !== t.key || document.hidden || !t.state || t.deleted || codeBusy) return;
    codeBusy = true;
    try {
      const s = await api("GET", `${hostBase(t.host)}/api/code/stat?${codeQ(t.root, t.path)}`).catch(() => null);
      if (!s || !codeOn || view !== "term" || codeShown !== t.key || (s.mtime === t.mtime && s.size === t.size)) return;
      const f = await readCodeFile(t).catch(() => null);
      if (!f || codeShown !== t.key || f.version === t.version) { if (f) Object.assign(t, { mtime: f.mtime, size: f.size }); return; }
      if (f.version === t.conflictVer) { Object.assign(t, { mtime: f.mtime, size: f.size }); return; }
      if (t.dirty) { if (!$("#codepane .codeconflict")) codeConflict(t, f); return; }
      await reloadCodeTab(t, f);
      codeStatus(t, "Reloaded: changed on disk");
      setTimeout(() => { if (codeShown === t.key) codeStatus(t); }, 2000);
    } finally { codeBusy = false; }
  }, 2000);
}
$("#codewrap").onclick = async () => {
  codeWrap = !codeWrap;
  try { localStorage.setItem("deck-code-wrap", codeWrap ? "1" : "0"); } catch { /* fine */ }
  $("#codewrap").setAttribute("aria-pressed", codeWrap);
  if (!cmView) return;
  const L = await loadCodeMirror();
  cmView.dispatch({ effects: cmCompart.wrap.reconfigure(codeWrap ? L.view.EditorView.lineWrapping : []) });
  for (const t of codeTabs) if (t.state && t.key !== cmShownKey) t.state = t.state.update({ effects: cmCompart.wrap.reconfigure(codeWrap ? L.view.EditorView.lineWrapping : []) }).state;
};
$("#codewrap").setAttribute("aria-pressed", codeWrap);
function codeRetheme() {
  if (!cmLib) return;
  cmLib.then((L) => {
    if (cmView && cmShownKey) cmView.dispatch({ effects: cmCompart.theme.reconfigure(cmTheme(L)) });
  });
}
$("#codebody").addEventListener("pointerup", (e) => setTimeout(() => {
  if (!e.target.closest?.(".cm-content")) return;
  const t = codeTabs.find((x) => x.key === codeShown);
  if (!cmView || !cmView.dom.isConnected || cmShownKey !== t?.key) return;
  const sel = cmView.state.selection.main;
  if (sel.empty) return;
  const q = cmView.state.sliceDoc(sel.from, sel.to);
  if (q.trim().length < 3) return;
  const a = cmView.state.doc.lineAt(sel.from).number, b = cmView.state.doc.lineAt(sel.to).number;
  const where = `${t.path}, line${a === b ? ` ${a}` : `s ${a}-${b}`}`;
  attachQuote({ id: "quote", kind: "quote", open: false, text: q, title: `${where}: “${q.trim().slice(0, 60)}${q.length > 60 ? "…" : ""}”`, from: where });
}, 0));

// ---- Git panel and editable @codemirror/merge diff (Phases 1-4) ----
let gitState = null, gitTab = "files", gitReq = 0, gitBusy = false;
const tabGitCache = new Map();
function tabDir(t) {
  const base = (t.root || "").replace(/\/+$/, "");
  const i = (t.path || "").lastIndexOf("/");
  return i > 0 ? `${base}/${t.path.slice(0, i)}` : (t.root || "");
}
function tabInCurrentRepo(t) {
  if (!t || !gitState?.is_repo || !codeRoot || t.host !== codeRoot.host) return false;
  const norm = (p) => String(p || "").replace(/\\/g, "/").replace(/\/+$/, "");
  const tr = norm(t.root);
  return tr === norm(codeRoot.root) || tr === norm(gitState.root);
}
function tabCanDiff(t) {
  if (!t || t.note) return false;
  if (t.deleted) return true;
  if (t.canDiff != null) return Boolean(t.canDiff);
  return tabInCurrentRepo(t);
}
async function probeTabGit(t) {
  if (!t || t.note || t.deleted) return;
  if (tabInCurrentRepo(t)) {
    if (t.canDiff !== true) { t.canDiff = true; if (codeShown === t.key) codeStatus(t); }
    return;
  }
  const dir = tabDir(t);
  if (!dir) return;
  const ck = `${t.host}|${dir}`;
  if (tabGitCache.has(ck)) {
    t.canDiff = tabGitCache.get(ck);
    if (codeShown === t.key) codeStatus(t);
    return;
  }
  try {
    const st = await gitApi("GET", `/api/git/status?root=${encodeURIComponent(dir)}`, null, t.host);
    const ok = Boolean(st?.is_repo);
    tabGitCache.set(ck, ok);
    if (tabGitCache.size > 60) tabGitCache.delete(tabGitCache.keys().next().value);
    t.canDiff = ok;
    if (codeShown === t.key) codeStatus(t);
  } catch { /* ignore */ }
}
function setCodeSidebarTab(which) {
  gitTab = which === "git" ? "git" : "files";
  const isGit = gitTab === "git";
  $("#codetabfiles").classList.toggle("on", !isGit);
  $("#codetabfiles").setAttribute("aria-selected", String(!isGit));
  $("#codetabgit").classList.toggle("on", isGit);
  $("#codetabgit").setAttribute("aria-selected", String(isGit));
  $("#codetreelist").hidden = isGit;
  $("#codegit").hidden = !isGit;
  if (isGit) refreshGit(true);
}
$("#codetabfiles").onclick = () => setCodeSidebarTab("files");
$("#codetabgit").onclick = () => setCodeSidebarTab("git");

async function gitApi(method, path, body = null, host = codeRoot?.host) {
  return api(method, `${hostBase(host)}${path}`, body);
}
async function applyDiffToTab(t, on, { staged = false, quiet = false } = {}) {
  if (!t || t.note) return;
  const req = (t.diffReq = (t.diffReq || 0) + 1);
  if (!on) {
    if (t.deleted) return;
    t.diffOn = false;
    t.diffStaged = false;
    const L = await loadCodeMirror();
    if (req !== t.diffReq) return;
    if (cmView && cmShownKey === t.key) cmView.dispatch({ effects: cmCompart.merge.reconfigure([]) });
    else if (t.state) t.state = t.state.update({ effects: cmCompart.merge.reconfigure([]) }).state;
    if (codeShown === t.key) codeStatus(t);
    return;
  }
  try {
    const d = await gitApi("GET", `/api/git/diff?${codeQ(t.root, t.path)}${staged ? "&staged=1" : ""}`, null, t.host);
    if (req !== t.diffReq) return;
    t.diffBase = d.base_text ?? "";
    t.diffOn = true;
    t.diffStaged = Boolean(staged);
    t.canDiff = true;
    if (d.deleted) {
      t.deleted = true;
      t.readOnly = true;
      t.dirty = false;
      t.saved = "";
    }
    const L = await loadCodeMirror();
    if (req !== t.diffReq) return;
    const effects = [cmCompart.merge.reconfigure(mergeExt(L, t))];
    if (d.deleted) effects.push(cmCompart.readOnly.reconfigure(readOnlyExt(L, true)));
    if (cmView && cmShownKey === t.key) {
      if (d.deleted && cmView.state.doc.length) {
        cmView.dispatch({ changes: { from: 0, to: cmView.state.doc.length, insert: "" }, effects });
      } else {
        cmView.dispatch({ effects });
      }
      t.state = cmView.state;
    } else if (t.state) {
      t.state = t.state.update({ ...(d.deleted && t.state.doc.length ? { changes: { from: 0, to: t.state.doc.length, insert: "" } } : {}), effects }).state;
    }
    if (codeShown === t.key) codeStatus(t);
    if (!quiet && !d.deleted && tabDocText(t) === t.diffBase) toast(`No Git changes for ${t.name}`);
  } catch (e) {
    if (req === t.diffReq) toast(`Diff: ${e.message}`);
  }
}
$("#codediff").onclick = () => {
  const t = codeTabs.find((x) => x.key === codeShown);
  if (t && !t.deleted) applyDiffToTab(t, !t.diffOn);
};
for (const [id, dir] of [["#codediffprev", -1], ["#codediffnext", 1]]) $(id).onclick = async () => {
  if (!cmView || !cmShownKey) return;
  const L = await loadCodeMirror();
  (dir < 0 ? L.merge.goToPreviousChunk : L.merge.goToNextChunk)(cmView);
  cmView.focus();
};

async function openDeletedDiffTab(host, root, path, d, staged = false) {
  const key = codeKey(host, root, path);
  let t = codeTabs.find((x) => x.key === key);
  if (!t) {
    t = { key, host, root, path, name: path.split("/").pop(), state: null, dirty: false };
    codeTabs.push(t);
  }
  Object.assign(t, { note: null, deleted: true, readOnly: true, dirty: false, saved: "", diffOn: true, diffStaged: Boolean(staged), diffBase: d.base_text ?? "", canDiff: true });
  t.state = await makeState(t, "");
  saveCode();
  await showCodeTab(key);
}
async function openGitDiffFile(path, { staged = false, deleted = false } = {}) {
  if (!codeRoot || !gitState?.is_repo) return;
  const root = gitState.root || codeRoot.root;
  const host = codeRoot.host;
  if (deleted) {
    try {
      const d = await gitApi("GET", `/api/git/diff?${codeQ(root, path)}${staged ? "&staged=1" : ""}`, null, host);
      if (d.deleted) { await openDeletedDiffTab(host, root, path, d, staged); return; }
    } catch (e) {
      toast(`Diff: ${e.message}`);
      return;
    }
  }
  await openCodeFile(host, root, path);
  const key = codeKey(host, root, path);
  const t = codeTabs.find((x) => x.key === key);
  if (!t) return;
  if (!t.state && !t.note) {
    try {
      const d = await gitApi("GET", `/api/git/diff?${codeQ(root, path)}${staged ? "&staged=1" : ""}`, null, host);
      if (d.deleted) { await openDeletedDiffTab(host, root, path, d, staged); return; }
    } catch { /* keep openCodeFile error */ }
    return;
  }
  if (!t.note) await applyDiffToTab(t, true, { staged, quiet: true });
}

async function refreshGit(force = false) {
  if (!codeOn || !codeRoot) return;
  if (gitBusy && !force) return;
  const mine = ++gitReq;
  gitBusy = true;
  try {
    const st = await gitApi("GET", `/api/git/status?root=${encodeURIComponent(codeRoot.root)}`, null, codeRoot.host);
    if (mine !== gitReq) return;
    gitState = st;
    renderGitPanel();
    const cur = codeTabs.find((x) => x.key === codeShown);
    if (cur) {
      if (tabInCurrentRepo(cur)) cur.canDiff = true;
      else if (cur.canDiff == null) probeTabGit(cur);
      codeStatus(cur);
      if (cur.diffOn && tabCanDiff(cur)) applyDiffToTab(cur, true, { staged: !!cur.diffStaged, quiet: true });
    }
    if (st.is_repo && gitTab === "git") refreshCheckpoints();
  } catch {
    if (mine === gitReq) { gitState = null; renderGitPanel(); }
  } finally {
    gitBusy = false;
  }
}

async function gitAction(fn, okMsg = "") {
  if (!gitState?.is_repo || !codeRoot) return;
  try {
    const res = await fn();
    if (res?.status) {
      gitState = res.status;
      renderGitPanel();
      const cur = codeTabs.find((x) => x.key === codeShown);
      if (cur?.diffOn && tabCanDiff(cur)) applyDiffToTab(cur, true, { staged: !!cur.diffStaged, quiet: true });
    } else await refreshGit(true);
    if (okMsg) toast(okMsg);
    return res;
  } catch (e) {
    toast(e.message || "Git action failed");
    return null;
  }
}

function renderGitPanel() {
  const head = $("#githead"), box = $("#gitcommitbox"), list = $("#gitfiles"), checks = $("#gitchecks");
  const badge = $("#gitbadge");
  const count = gitState?.is_repo ? (gitState.files || []).length : 0;
  badge.textContent = String(count);
  badge.hidden = !count;
  if (!gitState || !gitState.is_repo) {
    head.replaceChildren(h("p", { class: "codehint" }, codeRoot ? "Not a Git repository." : "Open a session folder to inspect Git."));
    box.hidden = true;
    checks.hidden = true;
    list.replaceChildren();
    return;
  }
  box.hidden = false;
  checks.hidden = false;
  $("#gitprbtn").hidden = !gitState.has_gh;
  const ab = [gitState.ahead ? `↑${gitState.ahead}` : "", gitState.behind ? `↓${gitState.behind}` : ""].filter(Boolean).join(" ");
  head.replaceChildren(
    h("div", { class: "gitbranchrow" },
      h("span", { class: "gitbranch", title: gitState.upstream || gitState.branch }, gitState.branch || "HEAD"),
      gitState.worktree ? h("span", { class: "gittag", title: "Linked Git worktree" }, "WT") : null,
      ab ? h("span", { class: "gitab", title: `${gitState.ahead} ahead, ${gitState.behind} behind` }, ab) : null,
      gitState.public_hint ? h("span", { class: "gittag warn", title: "Public repository" }, "PUB") : null));

  const files = gitState.files || [];
  const staged = files.filter((f) => f.staged);
  const unstaged = files.filter((f) => f.unstaged || f.untracked);
  const sections = [];
  const makeRow = (f, isStaged) => {
    const codeCh = isStaged ? f.index : (f.untracked ? "U" : f.worktree);
    const acts = [];
    if (isStaged) {
      acts.push(h("button", { type: "button", class: "gitact", title: "Unstage file", "aria-label": `Unstage ${f.path}`,
        onclick: (e) => { e.stopPropagation(); gitAction(() => gitApi("POST", "/api/git/unstage", { root: gitState.root, paths: [f.path] })); } }, "−"));
    } else {
      acts.push(h("button", { type: "button", class: "gitact", title: "Stage file", "aria-label": `Stage ${f.path}`,
        onclick: (e) => { e.stopPropagation(); gitAction(() => gitApi("POST", "/api/git/stage", { root: gitState.root, paths: [f.path] })); } }, "+"));
      acts.push(h("button", { type: "button", class: "gitact danger", title: "Discard changes (click twice)", "aria-label": `Discard ${f.path}`,
        onclick: (e) => {
          e.stopPropagation();
          if (!confirmTwice(e.currentTarget, "Discard?")) return;
          gitAction(async () => {
            const r = await gitApi("POST", "/api/git/discard", { root: gitState.root, paths: [f.path] });
            const openTab = codeTabs.find((x) => x.host === codeRoot.host && fullCodePath(x.root, x.path) === fullCodePath(gitState.root, f.path));
            if (openTab) await reloadCodeTab(openTab).catch(() => {});
            return r;
          }, `Discarded ${f.path}`);
        } }, "↩"));
    }
    return h("div", { class: "gitrow", title: f.orig_path ? `${f.orig_path} → ${f.path}` : f.path,
      onclick: () => openGitDiffFile(f.path, { staged: isStaged, deleted: codeCh === "D" }) },
      h("span", { class: `gitst st-${codeCh.toLowerCase()}` }, codeCh),
      h("span", { class: "gitpath" }, f.path),
      h("span", { class: "gitacts" }, ...acts));
  };
  if (staged.length) {
    sections.push(h("div", { class: "gitsec" },
      h("div", { class: "gitsechd" }, h("span", {}, `Staged (${staged.length})`),
        h("button", { type: "button", class: "ghost small", onclick: () => gitAction(() => gitApi("POST", "/api/git/unstage", { root: gitState.root, all: true })) }, "Unstage all")),
      ...staged.map((f) => makeRow(f, true))));
  }
  if (unstaged.length) {
    sections.push(h("div", { class: "gitsec" },
      h("div", { class: "gitsechd" }, h("span", {}, `Changes (${unstaged.length})`),
        h("button", { type: "button", class: "ghost small", onclick: () => gitAction(() => gitApi("POST", "/api/git/stage", { root: gitState.root, all: true })) }, "Stage all")),
      ...unstaged.map((f) => makeRow(f, false))));
  }
  if (!sections.length) sections.push(h("p", { class: "codehint" }, "Working tree clean."));
  list.replaceChildren(...sections);
}

$("#gitcommitbtn").onclick = async () => {
  const msg = $("#gitmsg").value.trim();
  if (!msg) return toast("Enter a commit message first");
  if (!gitState?.is_repo) return;
  const hasStaged = (gitState.files || []).some((f) => f.staged);
  const res = await gitAction(() => gitApi("POST", "/api/git/commit", { root: gitState.root, message: msg, stage_all: !hasStaged }));
  if (res) {
    $("#gitmsg").value = "";
    toast(`Committed ${res.oid || ""}`.trim());
    refreshGit(true);
  }
};
$("#gitpullbtn").onclick = async () => {
  const res = await gitAction(() => gitApi("POST", "/api/git/pull", { root: gitState.root }));
  if (res) toast(res.output || "Pulled");
};
let armedPublicPush = 0;
$("#gitpushbtn").onclick = async () => {
  if (!gitState?.is_repo) return;
  const confirmPublic = Date.now() < armedPublicPush;
  const res = await gitAction(() => gitApi("POST", "/api/git/push", { root: gitState.root, set_upstream: !gitState.upstream, confirm_public: confirmPublic }));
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
    const res = await gitApi("POST", "/api/git/pr", {
      root: gitState.root,
      title: $("#gitprtitle").value.trim(),
      base: $("#gitprbase").value.trim(),
      body: $("#gitprbody").value.trim(),
      draft: $("#gitprdraft").checked,
    });
    $("#gitpr").close();
    toast(res.url ? `PR created: ${res.url}` : "Pull request created");
    if (res.url) window.open(res.url, "_blank", "noopener");
  } catch (err) {
    $("#gitprerr").textContent = err.message || "PR creation failed";
  }
};

async function refreshCheckpoints() {
  if (!gitState?.is_repo || !codeRoot) return;
  try {
    const res = await gitApi("GET", `/api/git/checkpoints?root=${encodeURIComponent(gitState.root)}`, null, codeRoot.host);
    const items = res.checkpoints || [];
    $("#gitcheckcount").textContent = String(items.length);
    const list = $("#gitchecklist");
    if (!items.length) { list.replaceChildren(h("p", { class: "codehint" }, "No checkpoints yet.")); return; }
    list.replaceChildren(...items.map((cp) => {
      const when = cp.ts ? new Date(cp.ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "";
      return h("div", { class: "gitcprow", title: cp.ref },
        h("span", { class: "gitcplbl" }, `T${cp.turn}${cp.label ? ` · ${cp.label}` : ""}${when ? ` (${when})` : ""}`),
        h("button", { type: "button", class: "ghost small", onclick: async (e) => {
          if (!confirmTwice(e.currentTarget, "Restore?")) return;
          const r = await gitAction(() => gitApi("POST", "/api/git/checkpoints/restore", { root: gitState.root, ref: cp.ref }), `Restored checkpoint T${cp.turn}`);
          if (r) {
            const gRoot = normDir(gitState.root);
            for (const t of codeTabs) if (t.host === codeRoot.host && !t.dirty && (normDir(t.root) === gRoot || normDir(t.root).startsWith(`${gRoot}/`))) await reloadCodeTab(t).catch(() => {});
            refreshCheckpoints();
          }
        } }, "Restore"));
    }));
  } catch { /* ignore */ }
}
$("#gitsnapbtn").onclick = async (e) => {
  e.preventDefault(); e.stopPropagation();
  if (!gitState?.is_repo) return;
  const sess = (attached || "manual").split("/").pop();
  const res = await gitAction(() => gitApi("POST", "/api/git/checkpoints", { root: gitState.root, session: sess, label: "manual" }), "Checkpoint saved");
  if (res) { $("#gitchecks").open = true; refreshCheckpoints(); }
};
$("#gitchecks").addEventListener("toggle", () => { if ($("#gitchecks").open) refreshCheckpoints(); });

export { codeDirty, codeFollow, codeRetheme, codeShown, codeTabs, openCodeFile, refreshGit, setCode };
