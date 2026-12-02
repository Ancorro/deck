// Markdown renderer for agent replies and documents (XSS-escaped, KaTeX math, tables, folds).
import { copyText } from "./01-core.js";

function stepFence(line, fence) {
  if (!fence) {
    const m = line.match(/^(`{3,})(.*)$/);
    return m && !m[2].includes("`") ? { fence: m[1].length, lang: m[2] } : { fence: 0 };
  }
  return /^`{3,}[ \t]*$/.test(line) && line.trimEnd().length >= fence ? { fence: 0, closed: true } : { fence };
}
function chatMarkdown(text) {
  const lines = String(text ?? "").replace(/\r\n?/g, "\n").split("\n"), out = [];
  const flush = (a, b) => { if (b > a) out.push(mdBlocks(lines.slice(a, b).join("\n").replace(/^\n+|\n+$/g, ""))); };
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
    out.push(`<details class="cfold"><summary>${mdInline(head.summary)}</summary><div>${
      chatMarkdown(lines.slice(head.next, j).join("\n").replace(/^\n+|\n+$/g, ""))}</div></details>`);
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
const mdEsc = (t) => t.replace(/[\u0000\u0001\u0002]/g, "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
function mdCode(langText, code) {
  const lang = langText.trim().split(/\s+/)[0].replace(/[^a-zA-Z0-9_+#.-]/g, "");
  return `<div class="ccode"><div class="ccodebar"><span class="ccodelang">${mdEsc(lang || "text")}</span><button type="button" class="ccopy">Copy</button></div><pre><code>${mdEsc(code.replace(/\n$/, ""))}</code></pre></div>`;
}
function mdBlocks(text) {
  const lines = text.split("\n"), out = [];
  const prose = (ls) => { const s = ls.join("\n").replace(/^\n+|\n+$/g, ""); return s ? withMath(s, (t) => mdTables(t, mdInline)) : ""; };
  let para = [], fence = 0, lang = "", code = [];
  const flushPara = () => { if (para.length) { const p = prose(para); if (p) out.push(p); para = []; } };
  for (const l of lines) {
    const st = stepFence(l, fence);
    if (!fence && st.fence) { flushPara(); fence = st.fence; lang = st.lang; code = []; continue; }
    if (fence && st.closed) { out.push(mdCode(lang, code.join("\n"))); fence = 0; lang = ""; code = []; continue; }
    if (fence) code.push(l); else para.push(l);
  }
  if (fence) out.push(mdCode(lang, code.join("\n")));
  else flushPara();
  return out.join("");
}
function mdListItem(sp, bullet, txt, num = false) {
  const indent = Math.min(Math.floor(sp.replace(/\t/g, "  ").length / 2), 4);
  return `<span class="cli"${indent ? ` data-indent="${indent}"` : ""}><span class="cbul${num ? " cnum" : ""}">${bullet}</span><span class="clitxt">${txt}</span></span>`;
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
    .replace(/`([^`\n]+)`/g, (_, c) => keep(`<code>${c}</code>`))
    .replace(/\[([^\]\n]+)\]\(((?:https?:\/\/|mailto:)[^\s()<]+(?:\([^\s()<]*\)[^\s()<]*)*)\)/g,
      (_, label, url) => keep(`<a href="${url}" target="_blank" rel="noopener">${style(label)}</a>`)))
    .replace(/(https?:\/\/(?:[^\s<&\u0001]|&amp;)*(?:[^\s<&.,;:!?)\]\u0001]|&amp;))/g, '<a href="$1" target="_blank" rel="noopener">$1</a>')
    .replace(/(?:^&gt; ?.*(?:\n|$))+/gm, (q) => `<blockquote>${lines(q.replace(/\n$/, "").replace(/^&gt; ?/gm, ""))}</blockquote>`)));
}
function mdTables(text, inline) {
  text = String(text ?? "").replace(/[\u0000\u0001\u0002]/g, "");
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
  text = String(text ?? "").replace(/[\u0000\u0001\u0002]/g, "");
  const MATH = /(`[^`\n]+`)|\$\$([\s\S]+?)\$\$|\\\[([\s\S]+?)\\\]|\\\(([\s\S]+?)\\\)|\$(?=\S)((?:\\\$|[^$\n`])+?)(?<=\S)\$(?!\w)/g;
  if (!window.katex) return inline(text);
  const out = [];
  const marked = text.replace(MATH, (all, code, dd, sq, par, d) => {
    if (code) return all;
    try { out.push(katex.renderToString(dd ?? sq ?? par ?? d, { displayMode: dd !== undefined || sq !== undefined, throwOnError: false })); }
    catch { return all; }
    return `\u0000${out.length - 1}\u0000`;
  });
  return inline(marked).replace(/\u0000(\d+)\u0000/g, (_, n) => out[n]);
}
if (typeof document !== "undefined") {
  document.addEventListener("click", (e) => {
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

export { chatMarkdown };
