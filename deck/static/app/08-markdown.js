// @ts-check
// Markdown renderer for agent replies and documents (XSS-escaped, KaTeX math, Mermaid diagrams, tables, folds).
import { copyText } from "./01-core.js";

/** @typedef {{ live?: boolean; unclosed?: boolean }} MdOpts */
/** @typedef {NonNullable<Window["mermaid"]>} Mermaid */
/** @typedef {{ path: string; line: number }} FileRef */

const MERMAID_URL = "https://cdn.jsdelivr.net/npm/mermaid@11.17.2/dist/mermaid.min.js";
const MERMAID_SRI = "sha384-EOXBFmc3gx5mb+vn0vPvvGqACToJD24hhacX5Yx+8NUUQrHIle/Qi5Bg9o3zKwW2";
/** @type {Promise<Mermaid | null> | null} */
let mermaidLoad = null;
let mermaidSeq = 0, mermaidQueued = false, mermaidTheme = "";

/** @returns {Promise<Mermaid | null>} */
function loadMermaid() {
  if (window.mermaid) return Promise.resolve(window.mermaid);
  mermaidLoad ??= new Promise((resolve) => {
    const s = document.createElement("script");
    s.src = MERMAID_URL;
    s.integrity = MERMAID_SRI;
    s.crossOrigin = "anonymous";
    s.onload = () => resolve(window.mermaid || null);
    s.onerror = () => { mermaidLoad = null; resolve(null); };
    document.head.appendChild(s);
  });
  return mermaidLoad;
}
function scheduleMermaid() {
  if (typeof document === "undefined" || mermaidQueued) return;
  mermaidQueued = true;
  requestAnimationFrame(() => { mermaidQueued = false; void renderMermaid(false); });
}
/** @param {HTMLElement} el @param {HTMLElement} view @param {HTMLElement} pre @param {unknown} err */
function showMermaidError(el, view, pre, err) {
  view.hidden = true;
  pre.hidden = false;
  el.dataset.mmd = "err";
  const why = err instanceof Error ? err.message : typeof err === "string" && err;
  el.appendChild(Object.assign(document.createElement("div"), {
    className: "cmmderr", textContent: `Mermaid syntax error: ${why || "invalid diagram"}`,
  }));
}
/** @param {HTMLElement} el @param {Mermaid} mmd */
async function renderMermaidBlock(el, mmd) {
  const pre = el.querySelector("pre"), view = /** @type {HTMLElement | null} */ (el.querySelector(".cmmdview"));
  const src = (pre?.textContent || "").trim(); // the pre holds only the <code>
  if (!pre || !view || !src) return;
  el.dataset.mmd = "rendering";
  el.querySelector(".cmmderr")?.remove();
  try {
    const { svg } = await mmd.render(`deck-mmd-${++mermaidSeq}`, src);
    if (!el.isConnected) return;
    view.innerHTML = svg;
    const showSrc = el.dataset.showsrc === "1";
    view.hidden = showSrc;
    pre.hidden = !showSrc;
    el.dataset.mmd = "done";
  } catch (err) {
    if (el.isConnected) showMermaidError(el, view, pre, err);
  }
}
/** @param {boolean} force redraw every diagram (theme change), not just new ones */
async function renderMermaid(force) {
  const blocks = /** @type {NodeListOf<HTMLElement>} */ (document.querySelectorAll(force ? ".cmermaid" : '.cmermaid[data-mmd="pending"]'));
  if (!blocks.length) return;
  const mmd = await loadMermaid();
  if (!mmd) return;
  const theme = document.documentElement.dataset.theme === "light" ? "default" : "dark";
  if (mermaidTheme !== theme) {
    mermaidTheme = theme;
    mmd.initialize({ startOnLoad: false, securityLevel: "strict", theme, suppressErrorRendering: true });
  }
  for (const el of blocks) await renderMermaidBlock(el, mmd);
}
function rethemeMermaid() {
  if (document.querySelector(".cmermaid")) void renderMermaid(true);
}

/** @param {string} line @param {number} fence @returns {{ fence: number; lang?: string; closed?: boolean }} */
function stepFence(line, fence) {
  if (!fence) {
    const m = line.match(/^(`{3,})(.*)$/);
    return m && !m[2].includes("`") ? { fence: m[1].length, lang: m[2] } : { fence: 0 };
  }
  return /^`{3,}[ \t]*$/.test(line) && line.trimEnd().length >= fence ? { fence: 0, closed: true } : { fence };
}
/** @param {string[]} lines @param {number} i @returns {{ summary: string; next: number } | null} */
function detailsHead(lines, i) {
  const m = lines[i].match(/^\s*<details>\s*(?:<summary>(.*?)<\/summary>\s*)?$/i);
  if (!m) return null;
  if (m[1] !== undefined) return { summary: m[1], next: i + 1 };
  const s = lines[i + 1]?.match(/^\s*<summary>(.*?)<\/summary>\s*$/i);
  return s ? { summary: s[1], next: i + 2 } : { summary: "Details", next: i + 1 };
}
/** @param {string[]} lines @param {number} from @returns {number} the line of the matching </details>, or lines.length */
function detailsEnd(lines, from) {
  let depth = 1, fence = 0, j = from;
  for (; j < lines.length; j++) {
    fence = stepFence(lines[j], fence).fence;
    if (fence) continue;
    if (detailsHead(lines, j)) depth++;
    else if (/^\s*<\/details>\s*$/i.test(lines[j]) && !--depth) break;
  }
  return j;
}
/** @param {string[]} lines */
const joinTrim = (lines) => lines.join("\n").replace(/^\n+|\n+$/g, "");
/** @param {string | null | undefined} text @param {MdOpts} [opts] @returns {string} */
function chatMarkdown(text, opts = {}) {
  const lines = String(text ?? "").replace(/[\u0000\u0001\u0002]/g, "").replace(/\r\n?/g, "\n").split("\n");
  /** @type {string[]} */
  const out = [];
  /** @param {number} a @param {number} b */
  const flush = (a, b) => { if (b > a) out.push(mdBlocks(joinTrim(lines.slice(a, b)), opts)); };
  let from = 0, fence = 0;
  for (let i = 0; i < lines.length; i++) {
    fence = stepFence(lines[i], fence).fence;
    if (fence) continue;
    const head = detailsHead(lines, i);
    if (!head) continue;
    const j = detailsEnd(lines, head.next);
    if (j === lines.length) continue;
    flush(from, i);
    out.push(`<details class="cfold"><summary>${withMath(head.summary, mdInline)}</summary><div>${
      chatMarkdown(joinTrim(lines.slice(head.next, j)), opts)}</div></details>`);
    from = j + 1;
    i = j;
  }
  flush(from, lines.length);
  return out.join("");
}
/** @param {string} t */
const mdEsc = (t) => t.replace(/\u0001/g, "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
/** @param {string} raw */
function stripMathFences(raw) {
  const s = raw.trim();
  if (s.startsWith("$$") && s.endsWith("$$") && s.length > 4) return s.slice(2, -2).trim();
  if (s.startsWith("\\[") && s.endsWith("\\]") && s.length > 4) return s.slice(2, -2).trim();
  return s;
}
/** @param {string} low @param {string} raw */
const isLatexBlock = (low, raw) =>
  low === "math" || ((low === "latex" || low === "tex") && !/\\(?:documentclass|usepackage|begin\{document\})/.test(raw));
/** @param {string} raw @returns {string | null} rendered math, or null to show the block as plain code */
function katexBlock(raw) {
  if (typeof window === "undefined" || !window.katex) return null;
  try {
    return window.katex.renderToString(stripMathFences(raw), { displayMode: true, throwOnError: false });
  } catch {
    return null;
  }
}
const CODE_ACTS = '<span class="ccodeacts"><button type="button" class="csrcbtn">Source</button><button type="button" class="ccopy">Copy</button></span>';
/** @param {string} langText @param {string} code @param {MdOpts} opts */
function mdCode(langText, code, opts) {
  const lang = langText.trim().split(/\s+/)[0].replace(/[^a-zA-Z0-9_+#.-]/g, "");
  const low = lang.toLowerCase();
  const raw = code.replace(/\n$/, "");
  if (low === "mermaid" && !opts.live) {
    scheduleMermaid();
    return `<div class="ccode cmermaid" data-mmd="pending"><div class="ccodebar"><span class="ccodelang">mermaid</span>${CODE_ACTS}</div><div class="cmmdview" hidden></div><pre><code>${mdEsc(raw)}</code></pre></div>`;
  }
  const rendered = isLatexBlock(low, raw) && !(opts.live && opts.unclosed) ? katexBlock(raw) : null;
  if (rendered !== null) {
    return `<div class="ccode clatex"><div class="ccodebar"><span class="ccodelang">${mdEsc(lang || "latex")}</span>${CODE_ACTS}</div><div class="clatexview">${rendered}</div><pre hidden><code>${mdEsc(raw)}</code></pre></div>`;
  }
  return `<div class="ccode"><div class="ccodebar"><span class="ccodelang">${mdEsc(lang || "text")}</span><button type="button" class="ccopy">Copy</button></div><pre><code>${mdEsc(raw)}</code></pre></div>`;
}
/** @param {string} text @param {MdOpts} opts */
function mdBlocks(text, opts) {
  /** @type {string[]} */
  const out = [];
  /** @type {string[]} */
  let para = [], code = [];
  let fence = 0, lang = "";
  const flushPara = () => {
    const s = joinTrim(para);
    para = [];
    if (s) out.push(withMath(s, (t) => mdTables(t, mdInline)));
  };
  for (const l of text.split("\n")) {
    const st = stepFence(l, fence);
    if (!fence && st.fence) { flushPara(); fence = st.fence; lang = st.lang ?? ""; code = []; continue; }
    if (fence && st.closed) { out.push(mdCode(lang, code.join("\n"), opts)); fence = 0; lang = ""; code = []; continue; }
    if (fence) code.push(l); else para.push(l);
  }
  if (fence) out.push(mdCode(lang, code.join("\n"), { ...opts, unclosed: true }));
  else flushPara();
  return out.join("");
}
/** @param {string} sp @param {string} bullet @param {string} txt @param {boolean} [num] */
function mdListItem(sp, bullet, txt, num = false) {
  const indent = Math.min(Math.floor(sp.replace(/\t/g, "  ").length / 2), 4);
  return `<span class="cli"${indent ? ` data-indent="${indent}"` : ""}><span class="cbul${num ? " cnum" : ""}">${bullet}</span><span class="clitxt">${txt}</span></span>`;
}
/** @param {string} s */
function safeDecode(s) {
  try { return decodeURIComponent(s); } catch { return s; }
}
/** @param {string} body file URL after "file://" @returns {[string, number]} path part and #L line */
function splitFileFragment(body) {
  const hash = body.indexOf("#");
  const lm = hash >= 0 ? body.slice(hash + 1).match(/^L(\d+)/i) : null;
  const path = hash >= 0 ? body.slice(0, hash) : body;
  const q = path.indexOf("?");
  return [q >= 0 ? path.slice(0, q) : path, lm ? parseInt(lm[1], 10) || 0 : 0];
}
/** @param {string} body */
function fileUrlPath(body) {
  if (/^localhost\//i.test(body)) return body.slice(9);
  if (body.startsWith("/") || /^[A-Za-z]:[\\/]/.test(body)) return body;
  return `//${body}`;
}
/** @param {string} rawUrl @returns {FileRef | null} */
function parseFileUrl(rawUrl) {
  const unesc = rawUrl.replace(/&amp;/g, "&");
  if (!/^file:\/\//i.test(unesc)) return null;
  const [body, line] = splitFileFragment(unesc.slice(7));
  let decoded = safeDecode(fileUrlPath(body));
  if (/^\/[A-Za-z]:[\\/]/.test(decoded)) decoded = decoded.slice(1);
  if (!decoded || decoded === "/" || decoded === "//") return null;
  return { path: decoded, line };
}
const LOCAL_PATH = /^(?:[A-Za-z]:[\\/][^\\/]|~[\\/][^\\/]|\/(?:home|Users|tmp|var|etc|opt|mnt|nfs|data|srv|root|Volumes)\/[^/])/;
/** @param {string} s @param {boolean} allowSpaces */
function unsafePlainPath(s, allowSpaces) {
  if (!s || /^[a-z]+:\/\//i.test(s)) return true;
  if (/[<>"|*?\r\n`$;]|&&|\|\||&lt;|&gt;|&quot;/.test(s)) return true;
  return allowSpaces ? /\s--?[A-Za-z]/.test(s) : /\s/.test(s);
}
/** @param {string} s @returns {[string, number]} path and its :line or #Lline suffix */
function splitLineSuffix(s) {
  const hashM = s.match(/#L(\d+)(?:-L?\d+)?$/i);
  if (hashM) return [s.slice(0, -hashM[0].length), parseInt(hashM[1], 10) || 0];
  const colM = s.match(/:(\d+)(?::\d+)?$/);
  if (colM && s.length - colM[0].length > 2) return [s.slice(0, -colM[0].length), parseInt(colM[1], 10) || 0];
  return [s, 0];
}
/** @param {string} s @param {number} line */
function fileLike(s, line) {
  const base = s.split(/[\\/]/).filter(Boolean).pop() || "";
  if (!base || base === "." || base === "..") return false;
  // Require a file-like basename (contains a dot or an explicit line number) so bare folder paths aren't mislinked
  return Boolean(line) || /\.[A-Za-z0-9]{1,10}$/.test(base) || /^(?:Makefile|Dockerfile|LICENSE|README)$/i.test(base);
}
/** @param {string} raw @param {boolean} allowSpaces @returns {FileRef | null} */
function parsePlainFilePath(raw, allowSpaces) {
  const trimmed = raw.replace(/&amp;/g, "&").trim();
  if (unsafePlainPath(trimmed, allowSpaces)) return null;
  const [s, line] = splitLineSuffix(trimmed);
  if (!s || /[\\/]$/.test(s) || !LOCAL_PATH.test(s) || !fileLike(s, line)) return null;
  return { path: s, line };
}
/** @param {string} labelHtml @param {FileRef} parsed */
function fileLinkHtml(labelHtml, parsed) {
  const lineAttr = parsed.line ? ` data-file-line="${parsed.line}"` : "";
  const tip = parsed.line ? `${parsed.path}:${parsed.line}` : parsed.path;
  return `<button type="button" class="cfilelink" data-file-path="${mdEsc(parsed.path)}"${lineAttr} title="${mdEsc(tip)}">${labelHtml}</button>`;
}
const LINE_RE = /^(?:#{1,6} +(.*?)(?:\n{1,2}|$)|(?:---+|\*\*\*+|___+)[ \t]*(?:\n{1,2}|$)|([ \t]*)[-*] +(.*?)(?:\n|$)|([ \t]*)(\d{1,3}\.) +(.*?)(?:\n|$))/gm;
/** @param {string} all @param {(string | undefined)[]} groups heading, bullet indent and text, number indent, number and text */
function lineHtml(all, [hd, sp1, li1, sp2, num, li2]) {
  if (hd !== undefined) return `<span class="chd chd-${Math.min(all.indexOf(" "), 4)}">${hd}</span>`;
  if (li1 !== undefined) return mdListItem(sp1 ?? "", "•", li1);
  if (li2 !== undefined) return mdListItem(sp2 ?? "", num ?? "", li2, true);
  return '<hr class="chr">';
}
/** @param {string} t @returns {string} */
function mdInline(t) {
  /** @type {string[]} */
  const kept = [];
  /** @param {string} html */
  const keep = (html) => `\u0001${kept.push(html) - 1}\u0001`;
  /** @param {string} s @returns {string} */
  const back = (s) => s.replace(/\u0001(\d+)\u0001/g, (_, /** @type {string} */ n) => back(kept[Number(n)]));
  /** @param {string} s */
  const style = (s) => s
    .replace(/\*\*([^*\n]+)\*\*/g, "<b>$1</b>")
    .replace(/(^|[^*\w])\*(\S(?:[^*\n]*\S)?)\*(?![*\w])/g, "$1<i>$2</i>")
    .replace(/~~(?=\S)([^~\n]*?\S)~~/g, "<s>$1</s>");
  /** @param {string} s @returns {string} */
  const lines = (s) => s.replace(LINE_RE, (all, /** @type {(string | undefined)[]} */ ...g) => lineHtml(all, g));
  return back(lines(style(mdEsc(t)
    .replace(/`([^`\n]+)`/g, (_, /** @type {string} */ c) => {
      const parsed = parsePlainFilePath(c, true);
      return keep(parsed ? fileLinkHtml(`<code>${c}</code>`, parsed) : `<code>${c}</code>`);
    })
    .replace(/\[([^\]\n]+)\]\(((?:https?:\/\/|mailto:)[^\s()<]+(?:\([^\s()<]*\)[^\s()<]*)*)\)/g,
      (_, /** @type {string} */ label, /** @type {string} */ url) => keep(`<a href="${url}" target="_blank" rel="noopener">${style(label)}</a>`))
    .replace(/\[([^\]\n]+)\]\((?:&lt;(file:\/\/(?:(?!&gt;)[^\n])+)&gt;|(file:\/\/[^\s()<]+(?:\([^\s()<]*\)[^\s()<]*)*))\)/gi,
      (all, /** @type {string} */ label, /** @type {string | undefined} */ angleUrl, /** @type {string | undefined} */ plainUrl) => {
        const parsed = parseFileUrl(angleUrl ?? plainUrl ?? "");
        return parsed ? keep(fileLinkHtml(style(label), parsed)) : all;
      }))
    .replace(/(https?:\/\/(?:[^\s<&\u0000\u0001]|&amp;)*(?:[^\s<&.,;:!?)\]\u0000\u0001]|&amp;))/g, (u) => keep(`<a href="${u}" target="_blank" rel="noopener">${u}</a>`))
    .replace(/(file:\/\/(?:[^\s<&\u0000\u0001]|&amp;)*(?:[^\s<&.,;:!?)\]\u0000\u0001]|&amp;))/gi,
      (all) => {
        const parsed = parseFileUrl(all);
        if (!parsed) return all;
        const base = parsed.path.split(/[\\/]/).filter(Boolean).pop() || parsed.path;
        return keep(fileLinkHtml(mdEsc(parsed.line ? `${base}:${parsed.line}` : base), parsed));
      })
    .replace(/(^|[\s(\[])((?:[A-Za-z]:[\\/]|~[\\/]|\/(?:home|Users|tmp|var|etc|opt|mnt|nfs|data|srv|root|Volumes)\/)(?:[^\s<&\u0000\u0001]|&amp;)*(?:[^\s<&.,;:!?)\]\u0000\u0001]|&amp;))/g,
      (all, /** @type {string} */ lead, /** @type {string} */ rawPath) => {
        const parsed = parsePlainFilePath(rawPath, false);
        return parsed ? `${lead}${keep(fileLinkHtml(rawPath, parsed))}` : all;
      })
    .replace(/(?:^&gt; ?.*(?:\n|$))+/gm, (q) => `<blockquote>${lines(q.replace(/\n$/, "").replace(/^&gt; ?/gm, ""))}</blockquote>`)));
}
const TABLE_SEP = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/;
/** @param {string} l */
function tableRow(l) {
  /** @type {string[]} */
  const codes = [];
  const masked = l.trim().replace(/`[^`\n]+`/g, (s) => `\u0002${codes.push(s) - 1}\u0002`);
  return masked.replace(/^\|/, "").replace(/(?<!\\)\|$/, "").split(/(?<!\\)\|/)
    .map((c) => c.trim().replace(/\u0002(\d+)\u0002/g, (_, /** @type {string} */ i) => codes[Number(i)]).replace(/\\\|/g, "|"));
}
/** @param {string[]} lines @param {number} i */
function isTableHead(lines, i) {
  const head = lines[i], sep = lines[i + 1];
  return head.includes("|") && sep !== undefined && sep.includes("-") && (sep.includes("|") || head.trim().startsWith("|")) && TABLE_SEP.test(sep);
}
/** @param {string} c separator cell such as ":--:" */
function alignOf(c) {
  if (!c.endsWith(":")) return "";
  return c.startsWith(":") ? "center" : "right";
}
/** @param {string[]} lines @param {number} i @param {(s: string) => string} inline @returns {{ html: string; end: number }} */
function renderTable(lines, i, inline) {
  const align = tableRow(lines[i + 1]).map(alignOf), head = tableRow(lines[i]);
  /** @param {string} tag @param {string} c @param {number} k */
  const cell = (tag, c, k) => `<${tag}${align[k] ? ` style="text-align:${align[k]}"` : ""}>${inline(c)}</${tag}>`;
  let body = "", j = i + 2;
  for (; j < lines.length && lines[j].includes("|") && lines[j].trim(); j++) {
    const r = tableRow(lines[j]);
    body += `<tr>${head.map((_, k) => cell("td", r[k] ?? "", k)).join("")}</tr>`;
  }
  const html = `<div class="ctable"><table><thead><tr>${head.map((c, k) => cell("th", c, k)).join("")}</tr></thead><tbody>${body}</tbody></table></div>`;
  return { html, end: j - 1 };
}
/** @param {string} text @param {(s: string) => string} inline */
function mdTables(text, inline) {
  const lines = text.replace(/\u0002/g, "").split("\n");
  /** @type {string[]} */
  const out = [];
  /** @type {string[]} */
  let para = [];
  const flush = () => { if (para.length) out.push(inline(para.join("\n"))); para = []; };
  for (let i = 0; i < lines.length; i++) {
    if (!isTableHead(lines, i)) { para.push(lines[i]); continue; }
    const table = renderTable(lines, i, inline);
    if (para.at(-1) === "") para.pop();
    flush();
    out.push(table.html);
    i = table.end;
    if (lines[i + 1] === "") i++;
  }
  flush();
  return out.join("");
}
const MATH = /(`[^`\n]+`)|(?<!\\)\$\$([\s\S]+?)(?<!\\)\$\$|\\\[([\s\S]+?)\\\]|\\\(([\s\S]+?)\\\)|(\\begin\{(?:equation|align|alignat|gather|multline)\*?\}[\s\S]+?\\end\{(?:equation|align|alignat|gather|multline)\*?\})|(?<!\\)\$(?=\S)((?:\\\$|[^$\n`])+?)(?<=\S)(?<!\\)\$(?!\w)/g;
/** @param {string} text @param {(s: string) => string} inline */
function withMath(text, inline) {
  text = text.replace(/\u0000/g, "");
  const katex = typeof window === "undefined" ? undefined : window.katex;
  if (!katex) return inline(text);
  /** @type {string[]} */
  const out = [];
  const marked = text.replace(MATH, (all, /** @type {(string | undefined)[]} */ ...g) => {
    const [code, dd, sq, par, env, d] = g;
    if (code) return all;
    const display = dd !== undefined || sq !== undefined || env !== undefined;
    try { out.push(katex.renderToString(dd ?? sq ?? par ?? env ?? d ?? "", { displayMode: display, throwOnError: false })); }
    catch { return all; }
    return `\u0000${out.length - 1}\u0000`;
  });
  return inline(marked).replace(/\u0000(\d+)\u0000/g, (_, /** @type {string} */ n) => out[Number(n)]);
}

/** @param {HTMLElement} srcBtn Source/Preview toggle on a Mermaid or LaTeX block */
function toggleSource(srcBtn) {
  const wrap = /** @type {HTMLElement | null} */ (srcBtn.closest(".ccode"));
  const view = /** @type {HTMLElement | null | undefined} */ (wrap?.querySelector(".cmmdview, .clatexview"));
  const pre = wrap?.querySelector("pre");
  if (!wrap || !view || !pre) return;
  const toPreview = !pre.hidden && view.innerHTML.trim() !== "";
  pre.hidden = toPreview;
  view.hidden = !toPreview;
  wrap.dataset.showsrc = toPreview ? "0" : "1";
  srcBtn.textContent = toPreview ? "Source" : "Preview";
}
/** @type {WeakMap<HTMLElement, ReturnType<typeof setTimeout>>} */
const copyTimers = new WeakMap();
/** @param {HTMLElement} btn */
function copyCode(btn) {
  const code = btn.closest(".ccode")?.querySelector("code")?.textContent ?? "";
  copyText(code).then(() => {
    btn.textContent = "Copied";
    btn.classList.add("copied");
    clearTimeout(copyTimers.get(btn));
    copyTimers.set(btn, setTimeout(() => { btn.textContent = "Copy"; btn.classList.remove("copied"); }, 1200));
  }).catch(() => null); // a refused copy leaves the button saying Copy
}
if (typeof document !== "undefined") {
  document.addEventListener("click", (e) => {
    const t = /** @type {Element} */ (e.target);
    const srcBtn = /** @type {HTMLElement | null | undefined} */ (t.closest?.(".csrcbtn"));
    const copyBtn = /** @type {HTMLElement | null | undefined} */ (t.closest?.(".ccopy"));
    if (srcBtn) toggleSource(srcBtn);
    else if (copyBtn) copyCode(copyBtn);
  });
}

export { chatMarkdown, rethemeMermaid };
