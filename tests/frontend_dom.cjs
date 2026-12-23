const fs = require('node:fs');
const path = require('node:path');
const { pathToFileURL } = require('node:url');

const VOID = new Set(['area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'source', 'track', 'wbr']);
const RAW = new Set(['script', 'style', 'textarea', 'title']);
const BOOL = ['hidden', 'disabled', 'checked', 'open', 'readOnly', 'multiple', 'selected', 'required'];
const REFLECT = ['id', 'title', 'type', 'href', 'src', 'name', 'placeholder', 'role', 'download', 'target', 'rel', 'alt', 'lang'];

class Text {
  constructor(t) { this.nodeType = 3; this.data = String(t); this.parentNode = null; }
  get textContent() { return this.data; }
  set textContent(v) { this.data = String(v); }
  remove() { this.parentNode?._drop(this); }
}

class Ev {
  constructor(type, init = {}) {
    Object.assign(this, { bubbles: true, cancelable: true, ...init });
    this.type = type; this.defaultPrevented = false; this._stop = false; this._now = false;
  }
  preventDefault() { this.defaultPrevented = true; }
  stopPropagation() { this._stop = true; }
  stopImmediatePropagation() { this._stop = true; this._now = true; }
}

class Element {
  constructor(tag, doc) {
    this.nodeType = 1; this.tagName = tag.toUpperCase(); this.localName = tag.toLowerCase();
    this.ownerDocument = doc; this.attributes = new Map(); this.childNodes = []; this.parentNode = null;
    this._ls = {}; this.style = style(); this.scrollTop = 0; this.scrollLeft = 0; this.scrollHeight = 0;
    this.clientHeight = 0; this.clientWidth = 0; this.offsetHeight = 0; this.offsetWidth = 0;
    this._value = ''; this.selectionStart = 0; this.selectionEnd = 0;
    const el = this;
    this.dataset = new Proxy({}, {
      get: (_, k) => typeof k === 'string' ? el.getAttribute(`data-${kebab(k)}`) ?? undefined : undefined,
      set: (_, k, v) => { el.setAttribute(`data-${kebab(String(k))}`, v); return true; },
      deleteProperty: (_, k) => { el.removeAttribute(`data-${kebab(String(k))}`); return true; },
      has: (_, k) => el.hasAttribute(`data-${kebab(String(k))}`),
      ownKeys: () => [...el.attributes.keys()].filter((a) => a.startsWith('data-')).map((a) => camel(a.slice(5))),
      getOwnPropertyDescriptor: () => ({ enumerable: true, configurable: true }),
    });
    this.classList = {
      _get: () => (el.getAttribute('class') || '').split(/\s+/).filter(Boolean),
      _set: (l) => el.setAttribute('class', l.join(' ')),
      contains: (c) => el.classList._get().includes(c),
      add: (...cs) => el.classList._set([...new Set([...el.classList._get(), ...cs])]),
      remove: (...cs) => el.classList._set(el.classList._get().filter((c) => !cs.includes(c))),
      toggle: (c, on) => { const has = el.classList.contains(c); const want = on === undefined ? !has : !!on;
        if (want !== has) (want ? el.classList.add(c) : el.classList.remove(c)); return want; },
      get length() { return el.classList._get().length; },
    };
  }
  get className() { return this.getAttribute('class') || ''; }
  set className(v) { this.setAttribute('class', v); }
  get value() {
    if (this.localName === 'option' && !this._dirty) return this.getAttribute('value') ?? this.textContent;
    if (this.localName === 'input' && !this._dirty) return this.getAttribute('value') ?? '';
    if (this.localName === 'select' && !this._dirty) return (this.options.find((o) => o.selected) || this.options[0])?.value ?? '';
    return this.localName === 'textarea' && !this._dirty ? this.textContent : this._value;
  }
  set value(v) { this._value = String(v ?? ''); this._dirty = true; this.selectionStart = this.selectionEnd = this._value.length; }
  getAttribute(k) { return this.attributes.has(k) ? this.attributes.get(k) : null; }
  setAttribute(k, v) { this.attributes.set(k, String(v)); this._bump(); }
  removeAttribute(k) { if (this.attributes.delete(k)) this._bump(); }
  hasAttribute(k) { return this.attributes.has(k); }
  toggleAttribute(k, on) { const want = on ?? !this.hasAttribute(k); if (want) this.setAttribute(k, ''); else this.removeAttribute(k); return want; }
  _bump() { if (this.ownerDocument) this.ownerDocument._ver = (this.ownerDocument._ver || 0) + 1; }
  get children() { return this.childNodes.filter((n) => n.nodeType === 1); }
  get options() { return this.localName === 'select' ? this.querySelectorAll('option') : undefined; }
  get childElementCount() { return this.children.length; }
  get firstChild() { return this.childNodes[0] || null; }
  get firstElementChild() { return this.children[0] || null; }
  get lastElementChild() { return this.children.at(-1) || null; }
  get parentElement() { return this.parentNode?.nodeType === 1 ? this.parentNode : null; }
  _sib(d) { const s = this.parentNode?.children || []; return s[s.indexOf(this) + d] || null; }
  get nextElementSibling() { return this._sib(1); }
  get previousElementSibling() { const s = this.parentNode?.children || []; const i = s.indexOf(this); return i > 0 ? s[i - 1] : null; }
  get isConnected() { let n = this; while (n.parentNode) n = n.parentNode; return n === this.ownerDocument; }
  get textContent() { return this.childNodes.map((n) => n.textContent).join(''); }
  set textContent(v) { this.replaceChildren(); if (v !== '' && v != null) this.append(String(v)); }
  get innerText() { return this.textContent; }
  set innerText(v) { this.textContent = v; }
  get innerHTML() { return this._html ?? this.childNodes.map(html).join(''); }
  set innerHTML(v) { this.replaceChildren(...parse(String(v), this.ownerDocument)); this._html = String(v); }
  get outerHTML() { return html(this); }
  _node(k) { return typeof k === 'object' && k ? k : new Text(k); }
  _drop(n) { const i = this.childNodes.indexOf(n); if (i >= 0) { this.childNodes.splice(i, 1); this._bump(); } n.parentNode = null; this._html = undefined; }
  insertBefore(n, ref) {
    n = this._node(n);
    if (n.nodeType === 11) { for (const k of [...n.childNodes]) this.insertBefore(k, ref); return n; }
    n.parentNode?._drop(n);
    const i = ref ? this.childNodes.indexOf(ref) : -1;
    this.childNodes.splice(i < 0 ? this.childNodes.length : i, 0, n);
    n.parentNode = this; this._html = undefined; this._bump();
    return n;
  }
  appendChild(n) { return this.insertBefore(n, null); }
  append(...ns) { for (const n of ns) this.insertBefore(n, null); }
  prepend(...ns) { const ref = this.childNodes[0] || null; for (const n of ns) this.insertBefore(n, ref); }
  before(...ns) { for (const n of ns) this.parentNode?.insertBefore(n, this); }
  after(...ns) { const p = this.parentNode, next = p?.childNodes[p.childNodes.indexOf(this) + 1] || null; for (const n of ns) p?.insertBefore(n, next); }
  remove() { this.parentNode?._drop(this); }
  removeChild(n) { this._drop(n); return n; }
  replaceWith(...ns) { const p = this.parentNode; if (!p) return; this.after(...ns); this.remove(); }
  replaceChildren(...ns) { if (this.childNodes.length) { for (const n of [...this.childNodes]) n.parentNode = null; this.childNodes = []; this._html = undefined; this._bump(); } this.append(...ns); }
  contains(n) { for (let c = n; c; c = c.parentNode) if (c === this) return true; return false; }
  matches(sel) { return compileSel(sel)(this, this); }
  closest(sel) { const fn = compileSel(sel); for (let n = this; n && n.nodeType === 1; n = n.parentNode) if (fn(n, n)) return n; return null; }
  querySelectorAll(sel) {
    const fn = compileSel(sel), out = [];
    const walk = (r) => { for (const c of r.childNodes) if (c.nodeType === 1) { if (fn(c, this)) out.push(c); walk(c); } };
    walk(this);
    return out;
  }
  querySelector(sel) {
    if (this.nodeType === 9 && /^#[\w-]+$/.test(sel)) return this.getElementById(sel.slice(1));
    const fn = compileSel(sel);
    const find = (r) => {
      for (const c of r.childNodes) {
        if (c.nodeType !== 1) continue;
        if (fn(c, this)) return c;
        const hit = find(c);
        if (hit) return hit;
      }
      return null;
    };
    return find(this);
  }
  getElementsByTagName(t) {
    const low = t.toLowerCase(), out = [];
    const walk = (r) => { for (const c of r.childNodes) if (c.nodeType === 1) { if (low === '*' || c.localName === low) out.push(c); walk(c); } };
    walk(this);
    return out;
  }
  addEventListener(t, fn, opts) { (this._ls[t] ||= []).push({ fn, capture: opts === true || !!opts?.capture }); }
  removeEventListener(t, fn) { this._ls[t] = (this._ls[t] || []).filter((l) => l.fn !== fn); }
  dispatchEvent(ev) { return dispatch(this, ev); }
  click() { if (!this.disabled) this.dispatchEvent(new Ev('click')); }
  focus() { const d = this.ownerDocument; if (d.activeElement !== this) { d.activeElement?.blur?.(); d.activeElement = this; this.dispatchEvent(new Ev('focus', { bubbles: false })); } }
  blur() { const d = this.ownerDocument; if (d.activeElement === this) { d.activeElement = d.body; this.dispatchEvent(new Ev('blur', { bubbles: false })); } }
  select() { this.selectionStart = 0; this.selectionEnd = this.value.length; }
  setSelectionRange(a, b) { this.selectionStart = a; this.selectionEnd = b; }
  getBoundingClientRect() { return { left: 0, top: 0, right: this.clientWidth, bottom: this.clientHeight, width: this.clientWidth, height: this.clientHeight, x: 0, y: 0 }; }
  getClientRects() { return []; }
  scrollIntoView() {}
  scrollTo() {}
  setPointerCapture() {}
  releasePointerCapture() {}
  showModal() { this.open = true; }
  show() { this.open = true; }
  close() { if (!this.open) return; this.open = false; this.dispatchEvent(new Ev('close', { bubbles: false })); }
  showPopover() { this._pop = true; }
  hidePopover() { this._pop = false; }
  requestSubmit() { this.dispatchEvent(new Ev('submit')); }
  reset() { for (const e of this.querySelectorAll('input, select, textarea')) { e._dirty = false; e._value = ''; } }
  get elements() {
    const ver = this.ownerDocument?._ver ?? -1;
    if (this._els && this._elsVer === ver) return this._els;
    const list = this.querySelectorAll('input, select, textarea, button');
    const radios = (k) => list.filter((e) => e.type === 'radio' && e.name === k);
    const group = (k) => Object.defineProperty(radios(k), 'value', {
      get: () => radios(k).find((r) => r.checked)?.value ?? '',
      set: (v) => { for (const r of radios(k)) r.checked = r.value === v; },
    });
    const named = (k) => (radios(k).length > 1 ? group(k) : list.find((e) => e.name === k || e.id === k) ?? null);
    this._els = new Proxy(list, { get: (t, k) => (k === 'namedItem' ? named : typeof k === 'string' && !(k in t) ? named(k) : t[k]) });
    this._elsVer = ver;
    return this._els;
  }
}
for (const k of BOOL) {
  const attr = k.toLowerCase();
  Object.defineProperty(Element.prototype, k, {
    get() { return this.hasAttribute(attr); },
    set(v) { this.toggleAttribute(attr, !!v); },
  });
}
for (const k of REFLECT) {
  Object.defineProperty(Element.prototype, k, {
    get() { return this.getAttribute(k) ?? ''; },
    set(v) { this.setAttribute(k, v); },
  });
}

const kebab = (s) => s.replace(/[A-Z]/g, (c) => `-${c.toLowerCase()}`);
const camel = (s) => s.replace(/-([a-z])/g, (_, c) => c.toUpperCase());
function style() {
  const props = {};
  return new Proxy(props, {
    get: (t, k) => k === 'setProperty' ? (n, v) => { t[n] = String(v); } : k === 'removeProperty' ? (n) => { delete t[n]; }
      : k === 'getPropertyValue' ? (n) => t[n] ?? '' : t[k] ?? '',
    set: (t, k, v) => { t[k] = v; return true; },
  });
}
function descendants(root) {
  const out = [];
  const walk = (n) => { for (const c of n.childNodes) if (c.nodeType === 1) { out.push(c); walk(c); } };
  walk(root);
  return out;
}
function dispatch(target, ev) {
  ev.target ??= target;
  const chain = [];
  for (let n = target; n; n = n.parentNode || (n === target.ownerDocument ? target.ownerDocument.defaultView : null)) chain.push(n);
  const run = (n, capture) => {
    ev.currentTarget = n;
    for (const l of [...(n._ls?.[ev.type] || [])]) {
      if (l.capture !== capture && n !== target) continue;
      l.fn.call(n, ev);
      if (ev._now) return;
    }
    if (!capture && typeof n[`on${ev.type}`] === 'function') n[`on${ev.type}`](ev);
  };
  for (const n of [...chain].reverse()) { if (n !== target) run(n, true); if (ev._stop) return !ev.defaultPrevented; }
  run(target, false);
  if (ev.bubbles) for (const n of chain.slice(1)) { if (ev._stop) break; run(n, false); }
  return !ev.defaultPrevented;
}

function splitTop(s, sep) {
  const out = []; let depth = 0, quote = '', cur = '';
  for (const c of s) {
    if (quote) { if (c === quote) quote = ''; cur += c; continue; }
    if (c === '"' || c === "'") quote = c;
    if (c === '(' || c === '[') depth++;
    if (c === ')' || c === ']') depth--;
    if (depth === 0 && sep.test(c)) { out.push(cur); cur = ''; continue; }
    cur += c;
  }
  out.push(cur);
  return out;
}
function steps(sel) {
  const toks = splitTop(sel.trim().replace(/\s*>\s*/g, ' > '), /\s/).filter(Boolean);
  const out = []; let comb = ' ';
  for (const t of toks) { if (t === '>') { comb = '>'; continue; } out.push({ comb, sel: t }); comb = ' '; }
  return out;
}
const SEL_CACHE = new Map();
function compileCompound(s) {
  const re = /^(\*|[a-zA-Z][\w-]*)|#([\w-]+)|\.([\w-]+)|\[([\w-]+)(?:([\^$*~|]?=)(?:"([^"]*)"|'([^']*)'|([^\]]*)))?\]|:(not|is|where)\(((?:[^()]|\([^()]*\))*)\)|:([\w-]+)/g;
  const checks = [];
  let m, pos = 0;
  while ((m = re.exec(s)) && m.index === pos) {
    pos = re.lastIndex;
    if (m[1] && m[1] !== '*') { const tag = m[1].toLowerCase(); checks.push((el) => el.localName === tag); }
    else if (m[2]) { const id = m[2]; checks.push((el) => el.attributes.get('id') === id); }
    else if (m[3]) { const cls = m[3]; checks.push((el) => el.classList.contains(cls)); }
    else if (m[4]) {
      const attr = m[4], op = m[5], want = m[6] ?? m[7] ?? m[8];
      checks.push((el) => {
        const v = el.getAttribute(attr);
        if (v === null) return false;
        if (!op) return true;
        if (op === '=') return v === want;
        if (op === '^=') return v.startsWith(want);
        if (op === '$=') return v.endsWith(want);
        if (op === '*=') return v.includes(want);
        if (op === '~=') return v.split(/\s+/).includes(want);
        return true;
      });
    } else if (m[9] === 'not') { const sub = compileSel(m[10]); checks.push((el, scope) => !sub(el, scope)); }
    else if (m[9] === 'is' || m[9] === 'where') { const sub = compileSel(m[10]); checks.push((el, scope) => sub(el, scope)); }
    else if (m[11] === 'scope') checks.push((el, scope) => el === scope);
    else if (m[11] === 'checked') checks.push((el) => Boolean(el.checked));
    else if (m[11] === 'popover-open') checks.push((el) => Boolean(el._pop));
    else if (m[11] === 'first-child') checks.push((el) => el.parentNode?.children[0] === el);
  }
  if (pos !== s.length) throw new Error(`fake DOM: unsupported selector ${s}`);
  if (checks.length === 1) return checks[0];
  return (el, scope) => { for (const fn of checks) if (!fn(el, scope)) return false; return true; };
}
function matchChain(el, st, i, scope) {
  if (!st[i].fn(el, scope)) return false;
  if (i === 0) return true;
  if (st[i].comb === '>') return !!el.parentNode && el.parentNode.nodeType === 1 && matchChain(el.parentNode, st, i - 1, scope);
  for (let p = el.parentNode; p && p.nodeType === 1; p = p.parentNode) if (matchChain(p, st, i - 1, scope)) return true;
  return false;
}
function compileSel(sel) {
  let fn = SEL_CACHE.get(sel);
  if (fn) return fn;
  const chains = splitTop(sel, /,/).map((s) => steps(s).map(({ comb, sel: part }) => ({ comb, fn: compileCompound(part) }))).filter((st) => st.length);
  fn = chains.length === 1
    ? (el, scope) => matchChain(el, chains[0], chains[0].length - 1, scope)
    : (el, scope) => chains.some((st) => matchChain(el, st, st.length - 1, scope));
  SEL_CACHE.set(sel, fn);
  return fn;
}

const esc = (s) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
const unesc = (s) => s.replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&nbsp;/g, '\u00a0').replace(/&amp;/g, '&');
function html(n) {
  if (n.nodeType === 3) return esc(n.data);
  const attrs = [...n.attributes].map(([k, v]) => (v === '' ? ` ${k}` : ` ${k}="${v.replace(/"/g, '&quot;')}"`)).join('');
  return VOID.has(n.localName) ? `<${n.localName}${attrs}>` : `<${n.localName}${attrs}>${n.childNodes.map(html).join('')}</${n.localName}>`;
}
function parse(src, doc) {
  const root = new Element('fragment', doc);
  const stack = [root];
  const top = () => stack.at(-1);
  const re = /<!--[\s\S]*?-->|<!doctype[^>]*>|<\/([a-zA-Z][\w-]*)\s*>|<([a-zA-Z][\w-]*)((?:\s+[^\s=/>]+(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+))?)*)\s*(\/?)>|([^<]+|<)/gi;
  let m;
  while ((m = re.exec(src))) {
    if (m[5] !== undefined) { top().append(new Text(unesc(m[5]))); continue; }
    if (m[1]) {
      const t = m[1].toLowerCase();
      const i = stack.map((e) => e.localName).lastIndexOf(t);
      if (i > 0) stack.length = i;
      continue;
    }
    if (!m[2]) continue;
    const el = new Element(m[2], doc);
    for (const a of m[3].matchAll(/([^\s=/>]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?/g)) el.setAttribute(a[1], unesc(a[2] ?? a[3] ?? a[4] ?? ''));
    top().append(el);
    const tag = el.localName;
    if (RAW.has(tag)) {
      const end = src.toLowerCase().indexOf(`</${tag}`, re.lastIndex);
      const body = src.slice(re.lastIndex, end < 0 ? src.length : end);
      if (body) el.append(new Text(tag === 'textarea' ? unesc(body) : body));
      re.lastIndex = end < 0 ? src.length : src.indexOf('>', end) + 1;
    } else if (!VOID.has(tag) && !m[4]) stack.push(el);
  }
  return [...root.childNodes];
}

class Storage {
  constructor() { this.m = new Map(); }
  getItem(k) { return this.m.has(k) ? this.m.get(k) : null; }
  setItem(k, v) { this.m.set(k, String(v)); }
  removeItem(k) { this.m.delete(k); }
  clear() { this.m.clear(); }
  key(i) { return [...this.m.keys()][i] ?? null; }
  get length() { return this.m.size; }
}

class FakeSocket {
  constructor(url) { this.url = url; this.readyState = 0; this.sent = []; FakeSocket.all.push(this); }
  send(d) { this.sent.push(typeof d === 'string' ? JSON.parse(d) : d); }
  close() { this.readyState = 3; this.onclose?.({}); }
  open() { this.readyState = 1; this.onopen?.({}); }
  receive(data) { this.onmessage?.({ data: typeof data === 'string' ? data : JSON.stringify(data) }); }
}
FakeSocket.all = [];
FakeSocket.CONNECTING = 0; FakeSocket.OPEN = 1; FakeSocket.CLOSING = 2; FakeSocket.CLOSED = 3;

function quietHost(method, url) {
  const p = new URL(url, 'https://deck.test/').pathname.replace(/^\/peer\/[^/]+/, '');
  if (p === '/api/sessions/all') return { hosts: [{ name: 'home', online: true, sessions: [] }], sync: { rev: 1 } };
  if (p === '/api/buttons' || p === '/api/session-trash' || p === '/api/board' || p === '/api/shelf' || p === '/api/logins') return [];
  if (p === '/api/hosts') return { hosts: [], current: 'home' };
  if (p === '/api/settings') return { agents: ['claude', 'codex'], agent: 'claude' };
  if (p === '/api/plugins') return { plugins: [] };
  if (p === '/api/flowspec/workflows') return { workflows: [] };
  if (p === '/api/skills') return { skills: [] };
  if (p === '/api/models') return { providers: [] };
  return {};
}

function setupDom(opts = {}) {
  const { wide = true, coarse = false, fetch: answer = () => undefined, storage = {} } = opts;
  const doc = new Element('#document', null);
  doc.nodeType = 9;
  doc.ownerDocument = doc;
  Object.defineProperty(doc, 'isConnected', { get: () => true });
  const create = (t) => new Element(t, doc);
  const page = opts.html === false ? '<html><head></head><body></body></html>'
    : fs.readFileSync(path.join(__dirname, '../deck/static/index.html'), 'utf8');
  doc.append(...parse(page, doc));
  const docEl = doc.querySelector('html') || doc.appendChild(create('html'));
  Object.assign(doc, {
    documentElement: docEl, head: doc.querySelector('head'), body: doc.querySelector('body'),
    visibilityState: 'visible', fonts: { ready: Promise.resolve() },
    createElement: create, createElementNS: (_, t) => create(t), createTextNode: (t) => new Text(t),
    createDocumentFragment: () => { const f = create('fragment'); f.nodeType = 11; return f; },
    getElementById: (id) => {
      const k = String(id);
      if (doc._idsVer !== doc._ver) {
        const m = new Map();
        const walk = (r) => { for (const c of r.childNodes) if (c.nodeType === 1) { const cid = c.attributes.get('id'); if (cid && !m.has(cid)) m.set(cid, c); walk(c); } };
        walk(doc);
        doc._ids = m; doc._idsVer = doc._ver;
      }
      return doc._ids.get(k) || null;
    },
    execCommand: () => true,
  });
  doc.activeElement = doc.body;
  const win = {
    document: doc, innerWidth: 1400, innerHeight: 900, devicePixelRatio: 1, isSecureContext: true,
    location: new URL('https://deck.test/'), navigator: { language: 'en-US', clipboard: { writeText: async () => {} }, vibrate() {} },
    localStorage: new Storage(), sessionStorage: new Storage(), _ls: {},
    matchMedia: (q) => ({ matches: /pointer:\s*coarse/.test(q) ? coarse : /pointer:\s*fine/.test(q) ? !coarse
      : /min-width/.test(q) ? wide : false, addEventListener() {}, removeEventListener() {} }),
    getComputedStyle: () => new Proxy({ getPropertyValue: () => '' }, { get: (t, k) => t[k] ?? (/^(padding|border|margin)/.test(String(k)) ? '0px' : k === 'lineHeight' || k === 'fontSize' ? '16px' : '') }),
    requestAnimationFrame: (fn) => setTimeout(() => fn(Date.now()), 0), cancelAnimationFrame: (t) => clearTimeout(t),
    getSelection: () => ({ isCollapsed: true, toString: () => '', rangeCount: 0 }),
    addEventListener(t, fn) { (this._ls[t] ||= []).push({ fn, capture: false }); },
    removeEventListener(t, fn) { this._ls[t] = (this._ls[t] || []).filter((l) => l.fn !== fn); },
    dispatchEvent(ev) { return dispatch(doc, ev); },
    WebSocket: FakeSocket, Event: Ev, CustomEvent: Ev, KeyboardEvent: Ev, MouseEvent: Ev, Node: Element, Element, HTMLElement: Element,
    CSS: { escape: (s) => String(s).replace(/["\\]/g, '\\$&') },
    ResizeObserver: class { observe() {} disconnect() {} }, IntersectionObserver: class { observe() {} disconnect() {} },
    MutationObserver: class { observe() {} disconnect() {} },
    indexedDB: { open: () => { const r = {}; setTimeout(() => r.onerror?.()); return r; } },
    history: { pushState() {}, replaceState() {} },
    fetches: [],
  };
  win.window = win; win.self = win; win.globalThis = globalThis;
  doc.defaultView = win;
  const tags = { HTMLInputElement: 'input', HTMLSelectElement: 'select', HTMLTextAreaElement: 'textarea', HTMLButtonElement: 'button',
    HTMLFormElement: 'form', HTMLDialogElement: 'dialog', HTMLAnchorElement: 'a', HTMLImageElement: 'img', HTMLIFrameElement: 'iframe' };
  for (const [cls, tag] of Object.entries(tags)) win[cls] = { [Symbol.hasInstance]: (x) => x instanceof Element && x.localName === tag };
  for (const [k, v] of Object.entries(storage)) win.localStorage.setItem(k, typeof v === 'string' ? v : JSON.stringify(v));
  win.fetch = async (url, init = {}) => {
    const body = init.body && typeof init.body === 'string' ? JSON.parse(init.body) : init.body;
    win.fetches.push({ method: init.method || 'GET', url: String(url), body });
    const data = (await answer(init.method || 'GET', String(url), body)) ?? quietHost(init.method || 'GET', String(url));
    const ok = !(data && data.__status >= 400);
    return { ok, status: data?.__status || 200, statusText: ok ? 'OK' : 'Error', headers: { get: () => null }, json: async () => data ?? {}, blob: async () => ({}) };
  };
  for (const [k, v] of Object.entries(win)) {
    try { globalThis[k] = v; } catch { Object.defineProperty(globalThis, k, { value: v, configurable: true, writable: true }); }
  }
  for (const k of ['navigator', 'location', 'localStorage', 'window', 'document']) Object.defineProperty(globalThis, k, { value: win[k], configurable: true, writable: true });
  globalThis.addEventListener = win.addEventListener.bind(win);
  globalThis.removeEventListener = win.removeEventListener.bind(win);
  globalThis.Blob ??= class {};
  globalThis.FormData ??= class {};
  const [si, st] = [setInterval, setTimeout];
  globalThis.setInterval = (...a) => si(...a).unref();
  globalThis.setTimeout = (...a) => { const t = st(...a); t.unref?.(); return t; };
  return { document: doc, window: win, FakeSocket, Event: Ev };
}

const load = (rel) => {
  const [file, query = ''] = rel.split('?');
  return import(pathToFileURL(path.join(__dirname, '../deck/static', file)).href + (query && `?${query}`));
};
const realTimeout = setTimeout;
const tick = (ms = 0) => new Promise((r) => realTimeout(r, ms));

module.exports = { setupDom, load, tick, parse, Ev };
