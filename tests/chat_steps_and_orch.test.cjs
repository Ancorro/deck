const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const chatSrc = fs.readFileSync(path.join(__dirname, '../deck/static/app/07-chat.js'), 'utf8');
const start = chatSrc.indexOf('const STEP_ICON =');
const end = chatSrc.indexOf('function askDone(', start);

function makeNode(tag, attrs = {}, ...kids) {
  const el = {
    tag, attrs, className: attrs.class || '', hidden: 'hidden' in attrs, open: 'open' in attrs,
    children: [], dataset: {},
    classList: {
      add(...c) { el.className = [...new Set([...el.className.split(/\s+/).filter(Boolean), ...c])].join(' '); },
      toggle(c, on) {
        const set = new Set(el.className.split(/\s+/).filter(Boolean));
        if (on) set.add(c); else set.delete(c);
        el.className = [...set].join(' ');
      },
    },
    replaceChildren(...xs) { this.children = xs.flat().filter((x) => x != null && x !== false); },
    querySelector(sel) {
      for (const c of this.children) {
        if (!c || typeof c !== 'object') continue;
        if (sel === '.cout' && c.className.split(/\s+/).includes('cout')) return c;
        const found = c.querySelector?.(sel);
        if (found) return found;
      }
      return null;
    },
  };
  el.replaceChildren(...kids);
  return el;
}

function loadStepsEnv() {
  const ctx = {
    h: makeNode,
    prefs: {},
    chatView: { name: 'desk/s1', tools: new Map(), outs: new Map() },
    hostOf: () => 'desk',
    sentTo: () => null,
    notesChange: () => false,
    toolArg: () => '',
    toolBody: () => [],
    setToolOut: () => {},
    chatMarkdown: (t) => t,
    thinkBlock: (t) => makeNode('div', { class: 'cthink' }, t),
    chatFile: () => makeNode('div', { class: 'cfile' }),
  };
  vm.createContext(ctx);
  vm.runInContext(
    chatSrc.slice(start, end) +
    '\nthis.stepsCounts = stepsCounts; this.stepsWidget = stepsWidget; this.renderLiveSteps = renderLiveSteps; this.chatBlock = chatBlock;',
    ctx
  );
  return ctx;
}

test('chatBlock renders steps blocks as checklist widgets', () => {
  const { chatBlock } = loadStepsEnv();
  const a = chatBlock({ name: 'h/s1', tools: new Map(), outs: new Map() }, { kind: 'steps', items: [{ title: 'One', status: 'done' }, { title: 'Two', status: 'in_progress' }] });
  assert.equal(a.tag, 'details');
  assert.match(a.className, /\bcsteps\b/);
  const b = chatBlock({ name: 'h/s1', tools: new Map(), outs: new Map() }, { kind: 'steps', items: [] });
  assert.equal(b.tag, 'details');
  assert.match(b.className, /\bcsteps\b/);
});

test('renderLiveSteps shows active progress, windows >7 steps, and auto-hides when done and idle', () => {
  const { renderLiveSteps } = loadStepsEnv();
  const v = {
    working: true, stepsShut: false, stepsExpanded: false,
    stepsEl: makeNode('div', { class: 'chatsteps', hidden: '' }),
    steps: Array.from({ length: 10 }, (_, i) => ({
      title: `Step ${i + 1}`,
      status: i < 4 ? 'done' : i === 4 ? 'in_progress' : 'pending',
    })),
  };
  renderLiveSteps(v);
  assert.equal(v.stepsEl.hidden, false);
  const list = v.stepsEl.children[1];
  assert.equal(list.tag, 'ol');
  assert.match(list.children[0].className, /cstepmore/);
  assert.match(list.children.at(-1).className, /cstepmore/);

  v.steps = v.steps.map((s) => ({ ...s, status: 'done' }));
  v.working = false;
  renderLiveSteps(v);
  assert.equal(v.stepsEl.hidden, true);
});
