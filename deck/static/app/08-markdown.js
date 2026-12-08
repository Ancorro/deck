// Markdown renderer for agent replies and documents (XSS-escaped, KaTeX math, Mermaid diagrams, tables, folds).
import { copyText } from "./01-core.js";

const MERMAID_URL = "https://cdn.jsdelivr.net/npm/mermaid@11.17.2/dist/mermaid.min.js";
const MERMAID_SRI = "sha384-EOXBFmc3gx5mb+vn0vPvvGqACToJD24hhacX5Yx+8NUUQrHIle/Qi5Bg9o3zKwW2";
let mermaidLoad = null, mermaidSeq = 0, mermaidQueued = false, mermaidTheme = "";

function currentMermaidTheme() {
  return typeof document !== "undefined" && document.documentElement?.dataset?.theme === "light" ? "default" : "dark";
}
function loadMermaid() {
  if (typeof window === "undefined" || typeof document === "undefined") return Promise.resolve(null);
  if (window.mermaid) return Promise.resolve(window.mermaid);
  if (mermaidLoad) return mermaidLoad;
  mermaidLoad = new Promise((resolve) => {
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
  const run = () => { mermaidQueued = false; renderMermaid(); };
  if (typeof requestAnimationFrame === "function") requestAnimationFrame(run);
  else queueMicrotask(run);
}
async function renderMermaid(root = typeof document !== "undefined" ? document : null, { force = false } = {}) {
  if (!root || typeof root.querySelectorAll !== "function") return;
  const sel = force ? ".cmermaid" : '.cmermaid[data-mmd="pending"]';
  const blocks = [...root.querySelectorAll(sel)];
  if (!blocks.length) return;
  const mmd = await loadMermaid();
  if (!mmd) return;
  const theme = currentMermaidTheme();
  if (mermaidTheme !== theme) {
    mermaidTheme = theme;
    mmd.initialize({ startOnLoad: false, securityLevel: "strict", theme, suppressErrorRendering: true });
  }
  for (const el of blocks) {
    const pre = el.querySelector("pre"), code = pre?.querySelector("code"), view = el.querySelector(".cmmdview");
    if (!pre || !code || !view) continue;
    const src = (code.textContent || "").trim();
    if (!src) continue;
    el.dataset.mmd = "rendering";
    el.querySelector(".cmmderr")?.remove();
    try {
      const { svg } = await mmd.render(`deck-mmd-${++mermaidSeq}`, src);
      if (!el.isConnected) continue;
      view.innerHTML = svg;
      const showSrc = el.dataset.showsrc === "1";
      view.hidden = showSrc;
      pre.hidden = !showSrc;
      el.dataset.mmd = "done";
    } catch (err) {
      if (!el.isConnected) continue;
      view.hidden = true;
      pre.hidden = false;
      el.dataset.mmd = "err";
      const note = document.createElement("div");
      note.className = "cmmderr";
      note.textContent = `Mermaid syntax error: ${err?.message || err || "invalid diagram"}`;
      el.appendChild(note);
    }
  }
}
function rethemeMermaid() {
  if (typeof document === "undefined" || !document.querySelector(".cmermaid")) return;
  renderMermaid(document, { force: true });
}

function stepFence(line, fence) {
  if (!fence) {
    const m = line.match(/^(`{3,})(.*)$/);
    return m && !m[2].includes("`") ? { fence: m[1].length, lang: m[2] } : { fence: 0 };
  }
  return /^`{3,}[ \t]*$/.test(line) && line.trimEnd().length >= fence ? { fence: 0, closed: true } : { fence };
}
function chatMarkdown(text, opts) {
  const lines = String(text ?? "").replace(/[\u0000\u0001\u0002]/g, "").replace(/\r\n?/g, "\n").split("\n"), out = [];
  const flush = (a, b) => { if (b > a) out.push(mdBlocks(lines.slice(a, b).join("\n").replace(/^\n+|\n+$/g, ""), opts)); };
  let from = 0, fence = 0;
  for (let i = 0; i < lines.length; i++) {
    fence = stepFence(lines[i], fence).fence;
    if (fence) continue;
    const head = detailsHead(lines, i);
    if (!head) continue;
    let depth = 1, inner = 0, j = head.next;
    for (; j < lines.length; j++) {
      inner = stepFence(lines[j], inner).fence;
      if (inner) continue;
      if (detailsHead(lines, j)) depth++;
      else if (/^\s*<\/details>\s*$/i.test(lines[j]) && !--depth) break;
    }
    if (j === lines.length) continue;
    flush(from, i);
    out.push(`<details class="cfold"><summary>${withMath(head.summary, mdInline)}</summary><div>${
      chatMarkdown(lines.slice(head.next, j).join("\n").replace(/^\n+|\n+$/g, ""), opts)}</div></details>`);
    from = j + 1;
    i = j;
  }
  flush(from, lines.length);
  return out.join("");
}
function detailsHead(lines, i) {
  const m = lines[i].match(/^\s*<details>\s*(?:<summary>(.*?)<\/summary>\s*)?$/i);
  if (!m) return null;
  if (m[1] !== undefined) return { summary: m[1], next: i + 1 };
  const s = lines[i + 1]?.match(/^\s*<summary>(.*?)<\/summary>\s*$/i);
  return s ? { summary: s[1], next: i + 2 } : { summary: "Details", next: i + 1 };
}
const mdEsc = (t) => t.replace(/\u0001/g, "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
function stripMathFences(raw) {
  const s = raw.trim();
  if (s.startsWith("$$") && s.endsWith("$$") && s.length > 4) return s.slice(2, -2).trim();
  if (s.startsWith("\\[") && s.endsWith("\\]") && s.length > 4) return s.slice(2, -2).trim();
  return s;
}
function mdCode(langText, code, opts) {
  const lang = langText.trim().split(/\s+/)[0].replace(/[^a-zA-Z0-9_+#.-]/g, "");
  const low = lang.toLowerCase();
  const raw = code.replace(/\n$/, "");
  if (low === "mermaid" && !opts?.live) {
    scheduleMermaid();
    return `<div class="ccode cmermaid" data-mmd="pending"><div class="ccodebar"><span class="ccodelang">mermaid</span><span class="ccodeacts"><button type="button" class="csrcbtn">Source</button><button type="button" class="ccopy">Copy</button></span></div><div class="cmmdview" hidden></div><pre><code>${mdEsc(raw)}</code></pre></div>`;
  }
  const isLatexBlock = low === "math" || ((low === "latex" || low === "tex") && !/\\(?:documentclass|usepackage|begin\{document\})/.test(raw));
  if (isLatexBlock && !(opts?.live && opts?.unclosed) && typeof window !== "undefined" && window.katex) {
    try {
      const rendered = window.katex.renderToString(stripMathFences(raw), { displayMode: true, throwOnError: false });
      return `<div class="ccode clatex"><div class="ccodebar"><span class="ccodelang">${mdEsc(lang || "latex")}</span><span class="ccodeacts"><button type="button" class="csrcbtn">Source</button><button type="button" class="ccopy">Copy</button></span></div><div class="clatexview">${rendered}</div><pre hidden><code>${mdEsc(raw)}</code></pre></div>`;
    } catch { /* fall through to plain code block */ }
  }
  return `<div class="ccode"><div class="ccodebar"><span class="ccodelang">${mdEsc(lang || "text")}</span><button type="button" class="ccopy">Copy</button></div><pre><code>${mdEsc(raw)}</code></pre></div>`;
}
function mdBlocks(text, opts) {
  const lines = text.split("\n"), out = [];
  const prose = (ls) => { const s = ls.join("\n").replace(/^\n+|\n+$/g, ""); return s ? withMath(s, (t) => mdTables(t, mdInline)) : ""; };
  let para = [], fence = 0, lang = "", code = [];
  const flushPara = () => { if (para.length) { const p = prose(para); if (p) out.push(p); para = []; } };
  for (const l of lines) {
    const st = stepFence(l, fence);
    if (!fence && st.fence) { flushPara(); fence = st.fence; lang = st.lang; code = []; continue; }
    if (fence && st.closed) { out.push(mdCode(lang, code.join("\n"), opts)); fence = 0; lang = ""; code = []; continue; }
    if (fence) code.push(l); else para.push(l);
  }
  if (fence) out.push(mdCode(lang, code.join("\n"), { ...opts, unclosed: true }));
  else flushPara();
  return out.join("");
}
function mdListItem(sp, bullet, txt, num = false) {
  const indent = Math.min(Math.floor(sp.replace(/\t/g, "  ").length / 2), 4);
  return `<span class="cli"${indent ? ` data-indent="${indent}"` : ""}><span class="cbul${num ? " cnum" : ""}">${bullet}</span><span class="clitxt">${txt}</span></span>`;
}
function parseFileUrl(rawUrl) {
  const unesc = String(rawUrl || "").replace(/&amp;/g, "&");
  if (!/^file:\/\//i.test(unesc)) return null;
  let body = unesc.slice(7), line = 0;
  const hashIdx = body.indexOf("#");
  if (hashIdx >= 0) {
    const frag = body.slice(hashIdx + 1);
    body = body.slice(0, hashIdx);
    const lm = frag.match(/^L(\d+)/i);
    if (lm) line = parseInt(lm[1], 10) || 0;
  }
  const qIdx = body.indexOf("?");
  if (qIdx >= 0) body = body.slice(0, qIdx);
  if (/^localhost\//i.test(body)) body = body.slice(9);
  else if (!body.startsWith("/") && !/^[A-Za-z]:[\\/]/.test(body)) body = `//${body}`;
  let decoded = body;
  try { decoded = decodeURIComponent(body); } catch { /* keep raw */ }
  if (/^\/[A-Za-z]:[\\/]/.test(decoded)) decoded = decoded.slice(1);
  if (!decoded || decoded === "/" || decoded === "//") return null;
  return { path: decoded, line };
}
function parsePlainFilePath(raw, allowSpaces = false) {
  let s = String(raw || "").replace(/&amp;/g, "&").trim();
  if (!s || /^file:\/\//i.test(s) || /^[a-z]+:\/\//i.test(s)) return null;
  if (/[<>"|*?\r\n`$;]|&&|\|\||&lt;|&gt;|&quot;/.test(s)) return null;
  if (!allowSpaces && /\s/.test(s)) return null;
  if (allowSpaces && /\s--?[A-Za-z]/.test(s)) return null;
  let line = 0;
  const hashM = s.match(/#L(\d+)(?:-L?\d+)?$/i);
  if (hashM) {
    line = parseInt(hashM[1], 10) || 0;
    s = s.slice(0, -hashM[0].length);
  } else {
    const colM = s.match(/:(\d+)(?::\d+)?$/);
    if (colM && s.length - colM[0].length > 2) {
      line = parseInt(colM[1], 10) || 0;
      s = s.slice(0, -colM[0].length);
    }
  }
  if (!s || /[\\/]$/.test(s)) return null;
  const isWin = /^[A-Za-z]:[\\/][^\\/]/.test(s);
  const isHome = /^~[\\/][^\\/]/.test(s);
  const isUnix = /^\/(?:home|Users|tmp|var|etc|opt|mnt|nfs|data|srv|root|Volumes)\/[^/]/.test(s);
  if (!isWin && !isHome && !isUnix) return null;
  const base = s.split(/[\\/]/).filter(Boolean).pop() || "";
  if (!base || base === "." || base === "..") return null;
  // Require a file-like basename (contains a dot or an explicit line number) so bare folder paths aren't mislinked
  if (!line && !/\.[A-Za-z0-9]{1,10}$/.test(base) && !/^(?:Makefile|Dockerfile|LICENSE|README)$/i.test(base)) {
    return null;
  }
  return { path: s, line };
}
function fileLinkHtml(labelHtml, parsed) {
  const lineAttr = parsed.line ? ` data-file-line="${parsed.line}"` : "";
  const tip = parsed.line ? `${parsed.path}:${parsed.line}` : parsed.path;
  return `<button type="button" class="cfilelink" data-file-path="${mdEsc(parsed.path)}"${lineAttr} title="${mdEsc(tip)}">${labelHtml}</button>`;
}
function mdInline(t) {
  const kept = [], keep = (html) => `\u0001${kept.push(html) - 1}\u0001`;
  const back = (s) => s.replace(/\u0001(\d+)\u0001/g, (_, n) => back(kept[n]));
  const style = (s) => s
    .replace(/\*\*([^*\n]+)\*\*/g, "<b>$1</b>")
    .replace(/(^|[^*\w])\*(\S(?:[^*\n]*\S)?)\*(?![*\w])/g, "$1<i>$2</i>")
    .replace(/~~(?=\S)([^~\n]*?\S)~~/g, "<s>$1</s>");
  const lines = (s) => s.replace(
    /^(?:#{1,6} +(.*?)(?:\n{1,2}|$)|(?:---+|\*\*\*+|___+)[ \t]*(?:\n{1,2}|$)|([ \t]*)[-*] +(.*?)(?:\n|$)|([ \t]*)(\d{1,3}\.) +(.*?)(?:\n|$))/gm,
    (all, hd, sp1, li1, sp2, num, li2) => {
      if (hd !== undefined) return `<span class="chd chd-${Math.min(all.indexOf(" "), 4)}">${hd}</span>`;
      if (li1 !== undefined) return mdListItem(sp1, "•", li1);
      if (li2 !== undefined) return mdListItem(sp2, num, li2, true);
      return '<hr class="chr">';
    }
  );
  return back(lines(style(mdEsc(t)
    .replace(/`([^`\n]+)`/g, (_, c) => {
      const parsed = parsePlainFilePath(c, true);
      return keep(parsed ? fileLinkHtml(`<code>${c}</code>`, parsed) : `<code>${c}</code>`);
    })
    .replace(/\[([^\]\n]+)\]\(((?:https?:\/\/|mailto:)[^\s()<]+(?:\([^\s()<]*\)[^\s()<]*)*)\)/g,
      (_, label, url) => keep(`<a href="${url}" target="_blank" rel="noopener">${style(label)}</a>`))
    .replace(/\[([^\]\n]+)\]\((?:&lt;(file:\/\/(?:(?!&gt;)[^\n])+)&gt;|(file:\/\/[^\s()<]+(?:\([^\s()<]*\)[^\s()<]*)*))\)/gi,
      (all, label, angleUrl, plainUrl) => {
        const parsed = parseFileUrl(angleUrl || plainUrl);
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
      (all, lead, rawPath) => {
        const parsed = parsePlainFilePath(rawPath, false);
        return parsed ? `${lead}${keep(fileLinkHtml(rawPath, parsed))}` : all;
      })
    .replace(/(?:^&gt; ?.*(?:\n|$))+/gm, (q) => `<blockquote>${lines(q.replace(/\n$/, "").replace(/^&gt; ?/gm, ""))}</blockquote>`)));
}
function mdTables(text, inline) {
  text = String(text ?? "").replace(/\u0002/g, "");
  const SEP = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/;
  const row = (l) => {
    const codes = [];
    const masked = l.trim().replace(/`[^`\n]+`/g, (s) => `\u0002${codes.push(s) - 1}\u0002`);
    return masked.replace(/^\|/, "").replace(/(?<!\\)\|$/, "").split(/(?<!\\)\|/)
      .map((c) => c.trim().replace(/\u0002(\d+)\u0002/g, (_, i) => codes[i]).replace(/\\\|/g, "|"));
  };
  const lines = text.split("\n"), out = [];
  let para = [];
  const flush = () => { if (para.length) out.push(inline(para.join("\n"))); para = []; };
  for (let i = 0; i < lines.length; i++) {
    const sep = lines[i + 1];
    if (!lines[i].includes("|") || sep === undefined || !sep.includes("-") || !(sep.includes("|") || lines[i].trim().startsWith("|")) || !SEP.test(sep)) {
      para.push(lines[i]);
      continue;
    }
    const align = row(sep).map((c) => (c.startsWith(":") && c.endsWith(":") ? "center" : c.endsWith(":") ? "right" : ""));
    const cell = (tag, c, j) => `<${tag}${align[j] ? ` style="text-align:${align[j]}"` : ""}>${inline(c)}</${tag}>`;
    const head = row(lines[i]);
    let body = "";
    for (i += 2; i < lines.length && lines[i].includes("|") && lines[i].trim(); i++) {
      const r = row(lines[i]);
      body += `<tr>${head.map((_, j) => cell("td", r[j] ?? "", j)).join("")}</tr>`;
    }
    i--;
    if (para.length && para[para.length - 1] === "") para.pop();
    flush();
    out.push(`<div class="ctable"><table><thead><tr>${head.map((c, j) => cell("th", c, j)).join("")}</tr></thead><tbody>${body}</tbody></table></div>`);
    if (lines[i + 1] === "") i++;
  }
  flush();
  return out.join("");
}
function withMath(text, inline) {
  text = String(text ?? "").replace(/\u0000/g, "");
  const MATH = /(`[^`\n]+`)|(?<!\\)\$\$([\s\S]+?)(?<!\\)\$\$|\\\[([\s\S]+?)\\\]|\\\(([\s\S]+?)\\\)|(\\begin\{(?:equation|align|alignat|gather|multline)\*?\}[\s\S]+?\\end\{(?:equation|align|alignat|gather|multline)\*?\})|(?<!\\)\$(?=\S)((?:\\\$|[^$\n`])+?)(?<=\S)(?<!\\)\$(?!\w)/g;
  if (typeof window === "undefined" || !window.katex) return inline(text);
  const out = [];
  const marked = text.replace(MATH, (all, code, dd, sq, par, env, d) => {
    if (code) return all;
    const display = dd !== undefined || sq !== undefined || env !== undefined;
    try { out.push(window.katex.renderToString(dd ?? sq ?? par ?? env ?? d, { displayMode: display, throwOnError: false })); }
    catch { return all; }
    return `\u0000${out.length - 1}\u0000`;
  });
  return inline(marked).replace(/\u0000(\d+)\u0000/g, (_, n) => out[n]);
}
if (typeof document !== "undefined") {
  document.addEventListener("click", (e) => {
    const srcBtn = e.target.closest?.(".csrcbtn");
    if (srcBtn) {
      const wrap = srcBtn.closest(".ccode");
      const view = wrap?.querySelector(".cmmdview, .clatexview");
      const pre = wrap?.querySelector("pre");
      if (!wrap || !view || !pre) return;
      const showSrc = !pre.hidden;
      if (showSrc && view.innerHTML.trim()) {
        pre.hidden = true;
        view.hidden = false;
        wrap.dataset.showsrc = "0";
        srcBtn.textContent = "Source";
      } else {
        pre.hidden = false;
        view.hidden = true;
        wrap.dataset.showsrc = "1";
        srcBtn.textContent = "Preview";
      }
      return;
    }
    const btn = e.target.closest?.(".ccopy");
    if (!btn) return;
    const code = btn.closest(".ccode")?.querySelector("code")?.textContent ?? "";
    copyText(code).then(() => {
      btn.textContent = "Copied";
      btn.classList.add("copied");
      clearTimeout(btn._copyTimer);
      btn._copyTimer = setTimeout(() => { btn.textContent = "Copy"; btn.classList.remove("copied"); }, 1200);
    }).catch(() => {});
  });
}

export { chatMarkdown, parseFileUrl, renderMermaid, rethemeMermaid };
