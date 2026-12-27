const test = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const path = require("node:path");

const css = fs.readFileSync(path.join(__dirname, "..", "deck", "static", "style.css"), "utf8");

function outsidePc(text) {
  let out = "", i = 0;
  for (const m of text.matchAll(/:where\(html\.pc\)\s*\{/g)) {
    if (m.index < i) continue;
    out += text.slice(i, m.index);
    let depth = 1, j = m.index + m[0].length;
    for (; depth && j < text.length; j++) depth += text[j] === "{" ? 1 : text[j] === "}" ? -1 : 0;
    i = j;
  }
  return out + text.slice(i);
}

test("the shut tab strip hides each host's name and + (the + stuck out half cut)", () => {
  assert.match(css, /#padcol\.shut \.chiphost :is\(\.chname, \.chtemp, em, \.fchev, \.chnew\) \{ display: none; \}/);
});

test("a reply's buttons stay one line each; the row wraps instead", () => {
  assert.match(css, /\.cturnacts \{ display: flex; flex-wrap: wrap;/);
  assert.match(css, /\.cturnacts button \{ white-space: nowrap;/);
});

test("the key row's pinned right end covers the row's padding, in the surface's own colour", () => {
  assert.match(css, /\.keys \.kright \{[^}]*box-shadow: 8px 0 0 var\(--c-bg\)/);
});

test("a phone's open shelf is as wide as the open tab column, so the chat shows beside it; its header wraps", () => {
  const width = (sel) => css.match(new RegExp(`${sel} \\{[^}]*width: (min\\([^)]*\\))`))[1];
  assert.equal(width("#shelf:not\\(\\.shut\\)"), "min(48%, 210px)");
  assert.equal(width("#shelf:not\\(\\.shut\\)"), width("#padcol:not\\(\\.shut\\)"));
  assert.match(css, /#shelfrow \{[^}]*flex-wrap: wrap;/);
});

test("the shut tab strip and shut shelf share 14px width on a phone", () => {
  const phoneCss = outsidePc(css);
  assert.match(phoneCss, /#padcol \{[^}]*width: 14px;/);
  assert.match(phoneCss, /#shelf\.shut \{[^}]*width: 14px;/);
});

test("small PC browser windows keep PC layout via pointer: fine and html.pc, while phones stay in phone layout", () => {
  const vm = require("node:vm");
  const html = fs.readFileSync(path.join(__dirname, "..", "deck", "static", "index.html"), "utf8");
  const core = fs.readFileSync(path.join(__dirname, "..", "deck", "static", "app", "01-core.js"), "utf8");

  assert.doesNotMatch(css, /@media \(min-width: 1100px\)/);
  assert.doesNotMatch(css, /@media \(max-width: 1099px\)/);
  assert.match(css, /:where\(html\.pc\)\s*\{/);
  assert.match(css, /:where\(html:not\(\.pc\)\)\s*\{/);

  const headScript = html.match(/<script>\(\(\) => \{[\s\S]*?\}\)\(\);<\/script>/)[0].slice(8, -9);
  const runHead = ({ fine, width, search = "", savedPc = null, prefs = { pcui: 110, ui: 90, pcfont: 15, font: 12 } }) => {
    const classes = new Set();
    const props = {};
    const store = new Map([["deck-prefs", JSON.stringify(prefs)]]);
    if (savedPc !== null) store.set("deck-pc", savedPc);
    const ctx = {
      URLSearchParams,
      location: { search, protocol: "https:", hostname: "deck.example" },
      window: {},
      localStorage: {
        getItem: (k) => (store.has(k) ? store.get(k) : null),
        setItem: (k, v) => store.set(k, String(v)),
      },
      matchMedia: (q) => ({
        matches: q.includes("pointer: fine") && q.includes("1100px")
          ? (width >= 1100 || fine)
          : q.includes("pointer: fine") ? fine
          : q.includes("1100px") ? width >= 1100
          : false,
      }),
      document: {
        documentElement: {
          dataset: {},
          classList: {
            add: (c) => classes.add(c),
            toggle: (c, on) => (on ? classes.add(c) : classes.delete(c)),
          },
          style: { setProperty: (k, v) => { props[k] = v; } },
        },
      },
    };
    vm.runInNewContext(headScript, ctx);
    return { pc: classes.has("pc"), props, saved: store.get("deck-pc") };
  };

  const smallPc = runHead({ fine: true, width: 760 });
  assert.equal(smallPc.pc, true);
  assert.equal(smallPc.props["--uizoom"], 1.1);
  assert.equal(smallPc.props["--chatfont"], "15px");

  const phone = runHead({ fine: false, width: 393 });
  assert.equal(phone.pc, false);
  assert.equal(phone.props["--uizoom"], 0.9);
  assert.equal(phone.props["--chatfont"], "12px");

  assert.equal(runHead({ fine: true, width: 1440, search: "?pc=0" }).pc, false);
  assert.equal(runHead({ fine: false, width: 393, search: "?pc" }).pc, true);

  const wideSrc = core.slice(core.indexOf("const wideMq ="), core.indexOf("const sysDark ="));
  let mqMatches = true;
  const listeners = [];
  const classes = new Set();
  const coreCtx = {
    URLSearchParams,
    location: { search: "" },
    readKey: () => "",
    document: { documentElement: { classList: { toggle: (c, on) => (on ? classes.add(c) : classes.delete(c)) } } },
    window: {
      matchMedia: () => ({
        get matches() { return mqMatches; },
        addEventListener: (ev, fn) => { if (ev === "change") listeners.push(fn); },
      }),
    },
  };
  vm.runInNewContext(`${wideSrc}\nthis.wide = wide;`, coreCtx);
  assert.equal(coreCtx.wide.matches, true);
  assert.equal(classes.has("pc"), true);
  let changes = 0;
  coreCtx.wide.addEventListener("change", () => { changes++; });
  mqMatches = false;
  for (const fn of listeners) fn({});
  assert.equal(coreCtx.wide.matches, false);
  assert.equal(classes.has("pc"), false);
  assert.equal(changes, 1);
});

test("the agent picker wraps rather than running off a phone", () => {
  assert.match(css, /\.agentpick \{ display: grid; grid-template-columns: repeat\(auto-fit, minmax\(78px, 1fr\)\);/);
  assert.doesNotMatch(css, /\.agentpick \{[^}]*grid-auto-flow: column/);
});

test("one session trash for the whole Deck: every host's, each row marked with its host, actions sent to it", () => {
  const js = fs.readFileSync(path.join(__dirname, "..", "deck", "static", "app", "05-tabs.js"), "utf8");
  assert.match(js, /api\("GET", `\$\{hostBase\(host\)\}\/api\/session-trash`\)/);
  assert.match(js, /api\("POST", `\$\{hostBase\(it\.host\)\}\/api\/session-trash\/\$\{it\.id\}\/restore`\)/);
  assert.match(js, /api\("DELETE", `\$\{hostBase\(it\.host\)\}\/api\/session-trash\/\$\{it\.id\}`\)/);
  assert.match(js, /class: "trashhost"/);
});

test("text on the host colour turns dark when the colour is light", () => {
  const vm = require("node:vm");
  const js = fs.readFileSync(path.join(__dirname, "..", "deck", "static", "app", "13-settings.js"), "utf8");
  const normalized = js.replace(/\r\n/g, "\n");
  const src = normalized.slice(normalized.indexOf("function setPower"), normalized.indexOf("\n}\n", normalized.indexOf("function setPower")) + 3);
  const props = {};
  const ctx = { document: { documentElement: { style: { setProperty: (k, v) => { props[k] = v; }, removeProperty: (k) => { delete props[k]; } } } } };
  vm.runInNewContext(`${src}; this.setPower = setPower;`, ctx);
  ctx.setPower("#22c7b8"); assert.equal(props["--on-accent"], "#121311");
  ctx.setPower("#ff4f12"); assert.equal(props["--on-accent"], "#121311");
  ctx.setPower("#3d3dff"); assert.equal(props["--on-accent"], "#fff6f0");
  const css = fs.readFileSync(path.join(__dirname, "..", "deck", "static", "style.css"), "utf8");

function outsidePc(text) {
  let out = "", i = 0;
  for (const m of text.matchAll(/:where\(html\.pc\)\s*\{/g)) {
    if (m.index < i) continue;
    out += text.slice(i, m.index);
    let depth = 1, j = m.index + m[0].length;
    for (; depth && j < text.length; j++) depth += text[j] === "{" ? 1 : text[j] === "}" ? -1 : 0;
    i = j;
  }
  return out + text.slice(i);
}
  assert.doesNotMatch(css, /background: var\(--accent\);[^}]*color: #fff(6f0)?\b/);
});

const app = (f) => fs.readFileSync(path.join(__dirname, "..", "deck", "static", "app", f), "utf8");
const fnSrc = (js, head) => js.slice(js.indexOf(head), js.indexOf("\n}\n", js.indexOf(head)) + 3);

test("a settings reload keeps the open Model menu; opening another session closes it", () => {
  const vm = require("node:vm");
  const body = fnSrc(app("02-prefs.js"), "function placeHarness");
  const line = body.split("\n").find((l) => l.includes("closeMenu()"));
  let closed = 0;
  const ctx = { S: { menuReq: { rid: "m1" }, menuSession: "deck-agy-1", attached: "deck-agy-1" }, closeMenu: () => { closed++; } };
  vm.runInNewContext(`function rule() { ${line} }; this.rule = rule;`, ctx);
  ctx.rule(); assert.equal(closed, 0, "same session: the menu stays open");
  ctx.S.attached = "deck-claude-2"; ctx.rule(); assert.equal(closed, 1, "another session: its menu goes");
  ctx.S.menuReq = null; ctx.rule(); assert.equal(closed, 1, "no menu open: nothing to close");
});

test("mobile UI polish: snug tabbar, zero-jump 14px edge strips, two-row logins and board header", () => {
  assert.match(css, /\.brand \.tabbar \{ flex: 0 1 auto;/);
  assert.match(css, /\.termwrap:has\(#padcol:not\(\.shut\)\) \{ padding-left: 14px; \}/);
  assert.match(css, /\.termwrap:has\(#shelf:not\(\.shut\)\) \{ padding-right: 14px; \}/);
  assert.match(css, /\.setlogin-head \{ display: flex; align-items: center; justify-content: space-between;/);
  assert.match(fs.readFileSync(path.join(__dirname, "..", "plugins", "board", "page", "style.css"), "utf8"), /\.boardfilters \{ order: 3; flex: 1 0 100%; \}/);
});

test("mobile CSS: slashmenu anchors to .composer, skillshelf is a 14px/overlay drawer, and webpane shows in plugging mode", () => {
  const phoneCss = outsidePc(css);
  assert.match(phoneCss, /\.composer\s*\{\s*position:\s*relative;/);
  assert.match(phoneCss, /\.slashmenu\s*\{\s*left:\s*8px;\s*right:\s*8px;\s*bottom:\s*calc\(100% \+ 4px\);/);
  assert.match(css, /:where\(html\.pc\)[\s\S]*#say \.msgfield,\s*#term\.chat #say \.msgfield\s*\{\s*position:\s*relative;/);
  assert.doesNotMatch(phoneCss, /^#docpane[^{]*#skillshelf[^{]*display:\s*none/m);
  assert.doesNotMatch(phoneCss, /^#docpane[^{]*#webpane[^{]*display:\s*none/m);
  assert.doesNotMatch(phoneCss, /^#docpane[^{]*data-view=web[^{]*display:\s*none/m);
  assert.match(phoneCss, /#webpane\[hidden\],\s*#skillshelf\[hidden\]\s*\{\s*display:\s*none;\s*\}/);
  assert.match(phoneCss, /#skillshelf\.shut\s*\{\s*width:\s*14px;/);
  assert.match(phoneCss, /#skillshelf:not\(\.shut\)\s*\{\s*position:\s*absolute;\s*top:\s*0;\s*right:\s*0;\s*bottom:\s*0;\s*z-index:\s*6;\s*width:\s*min\(64%, 240px\);/);
  assert.match(phoneCss, /\.termwrap:has\(#skillshelf:not\(\[hidden\]\):not\(\.shut\)\)\s*\{\s*padding-right:\s*14px;\s*\}/);
  assert.match(phoneCss, /\.skrow\s*\{/);
  assert.match(phoneCss, /#app\.plugging #screencol\s*\{\s*display:\s*none;\s*\}/);
  assert.match(phoneCss, /#pluginpane:not\(\[hidden\]\),\s*#app\.plugging :is\(#webpane, #shelf\):not\(\[hidden\]\)/);
  assert.match(phoneCss, /#webwide\s*\{\s*display:\s*none;\s*\}/);
});

test("mobile DOM: skillshelf, web view, non-UI plugins menu, and peer-online refresh work on phones", async () => {
  const { setupDom, load, tick, Ev } = require("./frontend_dom.cjs");
  const shelf = { id: "shelf", name: "shelf", displayName: "Review", builtin: true, enabled: true, hasUi: true, skills: [], rules: [] };
  const mcpOnly = { id: "egm", name: "egm", displayName: "EGM", enabled: true, hasUi: false, hasMcp: true, skills: ["a"], rules: [] };
  const labApp = { id: "labapp", name: "labapp", displayName: "LABAPP", enabled: true, hasUi: true, hasMcp: true, skills: [], rules: [] };
  let labOnline = false;
  let homePlugins = [shelf];
  let labPlugins = [shelf, labApp];
  const chatSess = { name: "deck-1", type: "claude", label: "Claude", chat: true, deck: true, running: true, created: 1 };

  const { document, window } = setupDom({
    wide: false,
    coarse: true,
    storage: { "deck-skill-shelf": "open" },
    fetch: (_m, url) => {
      if (url === "/api/hosts") return { hosts: [{ name: "home", current: true }, { name: "lab" }], current: "home" };
      if (url === "/api/sessions/all") {
        return { hosts: [{ name: "home", online: true, sessions: [chatSess] }, { name: "lab", online: labOnline, sessions: [] }], sync: { rev: 1 } };
      }
      if (url === "/api/screen") return { enabled: false };
      if (url === "/peer/lab/api/screen") return labOnline ? { enabled: true, path: "/vnc", password: "pw" } : { __status: 503 };
      if (url === "/peer/lab/api/screen/phone") return null;
      if (url === "/api/plugins") return { plugins: homePlugins };
      if (url === "/peer/lab/api/plugins") return labOnline ? { plugins: labPlugins } : { __status: 503 };
      if (url === "/api/skills") return { path: "~/infra/skills", skills: [{ name: "reports", description: "Write reports", files: ["SKILL.md", "style.md"] }] };
      if (url === "/api/skills/file?path=reports%2Fstyle.md") return { text: "# Style guide" };
      return undefined;
    },
  });
  window.innerWidth = 360;
  window.innerHeight = 740;

  const core = await load("app/01-core.js");
  const prefs = await load("app/02-prefs.js");
  const chat = await load("app/07-chat.js");
  const composer = await load("app/09-composer.js");
  await load("screen.js");
  await load("app/14-start.js");
  await tick(30);

  const sk = document.getElementById("skillshelf");
  assert.equal(sk.classList.contains("shut"), true, "skillshelf starts shut on mobile");
  assert.equal(sk.hidden, false, "skillshelf is available in mobile Chat view");
  assert.equal(document.getElementById("screentab").hidden, true, "Stream hidden while peer screen offline");
  assert.equal(document.getElementById("plugindropbtn"), null, "Plugins menu hidden with only builtin shelf");

  core.S.chatView = chat.mainPane.view = { name: "home/deck-1" };
  core.S.attached = "home/deck-1";
  composer.useDraft("home/deck-1");
  document.getElementById("term").classList.add("chat");
  document.getElementById("skillshelfhead").click();
  await tick(20);
  assert.equal(sk.classList.contains("shut"), false);
  document.querySelector("#skillshelflist .skrow").click();
  assert.equal(document.getElementById("msg").value, "/reports ");
  assert.equal(sk.classList.contains("shut"), true, "tapping a skill row shuts skillshelf on mobile");

  document.getElementById("skillshelfhead").click();
  assert.equal(sk.classList.contains("shut"), false);
  document.querySelector("#skillshelflist .sktog").click();
  document.querySelector('#skillshelflist .skfile[data-path="reports/style.md"]').click();
  await tick(20);
  assert.equal(sk.classList.contains("shut"), true, "tapping a skill file shuts skillshelf");
  assert.ok(document.querySelector(".fullread"), "skill file opens in fullread on mobile");
  document.querySelector(".fullread")?.remove();

  document.getElementById("skillshelfhead").click();
  assert.equal(sk.classList.contains("shut"), false);
  document.getElementById("term").dispatchEvent(new Ev("click"));
  assert.equal(sk.classList.contains("shut"), true, "tapping outside shuts skillshelf on mobile");

  document.getElementById("webtab").click();
  assert.deepEqual(core.S.pane, { k: "web" });
  assert.equal(document.getElementById("webpane").hidden, false);
  assert.equal(document.getElementById("app").classList.contains("plugging"), true);
  assert.equal(sk.hidden, true);
  document.querySelector('.tabbar button[data-view="term"]').click();
  assert.deepEqual(core.S.pane, { k: "none" });
  assert.equal(document.getElementById("webpane").hidden, true);
  assert.equal(document.getElementById("app").classList.contains("plugging"), false);
  assert.equal(sk.hidden, false);

  homePlugins = [shelf, mcpOnly];
  labOnline = true;
  labPlugins = [shelf];
  core.shown(core.takeSessions({
    hosts: [{ name: "home", online: true, sessions: [chatSess] }, { name: "lab", online: true, sessions: [] }],
    sync: { rev: 2 },
  }));
  await tick(30);
  assert.equal(document.getElementById("screentab").hidden, false, "peer online refreshes Stream tab");
  const drop = document.getElementById("plugindropbtn");
  assert.ok(drop, "non-UI plugin reveals Plugins menu");
  drop.getBoundingClientRect = () => ({ left: 280, bottom: 38, right: 340, top: 10, width: 60, height: 28 });
  drop.click();
  const menu = document.getElementById("tabmenu");
  assert.ok(menu, "Plugins menu opens");
  assert.ok(parseFloat(menu.style.left) <= 360 - 8, "Plugins menu stays within 360px phone viewport");
  menu.querySelector(".pluginmenuitem").click();
  assert.equal(localStorage.getItem("deck-settab"), "plugins");
  document.getElementById("settings")?.close();

  labPlugins = [shelf, labApp];
  const { loadPlugins } = await load("app/13-plugins.js");
  await loadPlugins();
  document.getElementById("plugindropbtn").click();
  assert.deepEqual(document.querySelectorAll("#tabmenu .pluginmenuname").map((e) => e.textContent), ["LABAPP"]);
  prefs.syncTabBar();

  core.S.prefs.mobileui = true;
  core.S.prefs.tabfolders = [{ id: "f1", title: "Experiments", open: true, tabs: ["home/deck-1"] }];
  core.emitEvent("prefs", undefined);
  const folder = document.querySelector("#mobrail .mobrail-folder");
  assert.equal(folder.title, "Experiments", "the phone rail names a folder by its title");
  folder.click();
  assert.equal(document.getElementById("mobtitle").textContent, "Experiments");
});

