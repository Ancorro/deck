const test = require('node:test');
const assert = require('node:assert/strict');
const { setupDom, load, tick, Ev } = require('./frontend_dom.cjs');

const shelf = { id: 'shelf', name: 'shelf', displayName: 'Review', builtin: true, enabled: true, hasUi: true, skills: [], rules: [] };
const app = (id) => ({ id, name: id, displayName: id.toUpperCase(), enabled: true, hasUi: true, hasMcp: true, skills: ['a'], rules: [] });

test('keep-alive iframes preserve mounted plugins and push live tool-result after cached open', async () => {
  let openCount = 0;
  const { document, window } = setupDom({
    fetch: (method, url, body) => {
      if (url === '/api/hosts') return { hosts: [], current: 'home' };
      if (url === '/api/sessions/all') return { sync: { rev: 1 }, hosts: [] };
      if (url === '/api/plugins') return { plugins: [shelf, app('alpha'), app('beta')] };
      if (url === '/api/plugins/alpha/open') {
        openCount += 1;
        if (body?.fast) return { server: 'srv', resourceUri: 'ui://alpha', htmlEtag: '"e1"', cached: true, toolResult: { v: 'cached' } };
        return { server: 'srv', resourceUri: 'ui://alpha', htmlEtag: '"e1"', cached: false, toolResult: { v: 'live' } };
      }
      if (url === '/api/plugins/beta/open') return { server: 'srv', resourceUri: 'ui://beta', htmlEtag: '"e2"', cached: false, toolResult: { v: 'b' } };
      return undefined;
    },
  });
  await load('app/14-start.js');
  await tick(20);

  document.querySelector('#plugindropbtn').click();
  document.querySelectorAll('#tabmenu .pluginmenuitem')[0].click();
  await tick(15);
  const alphaFrame = document.querySelector('#pluginbody iframe.active');
  assert.match(alphaFrame.src, /\/api\/plugins\/alpha\/ui\?server=srv&uri=ui%3A%2F%2Falpha&v=e1$/);

  const posted = [];
  alphaFrame.contentWindow = { postMessage: (m) => posted.push(m) };
  window.dispatchEvent(new Ev('message', { data: { jsonrpc: '2.0', method: 'ui/notifications/initialized' }, source: alphaFrame.contentWindow }));
  await tick(10);
  assert.ok(posted.some((m) => m.method === 'ui/notifications/tool-result' && m.params?.v === 'live'), 'live tool-result replaces cached');
  assert.equal(openCount, 2);

  // Switch to beta then back to alpha: alpha iframe stays mounted and hidden, no extra /open!
  document.querySelector('#plugindropbtn').click();
  document.querySelectorAll('#tabmenu .pluginmenuitem')[1].click();
  await tick(15);
  const betaFrame = document.querySelector('#pluginbody iframe.active');
  assert.match(betaFrame.src, /\/api\/plugins\/beta\/ui/);
  assert.equal(alphaFrame.hidden, true);
  assert.equal(betaFrame.hidden, false);

  document.querySelector('#plugindropbtn').click();
  document.querySelectorAll('#tabmenu .pluginmenuitem')[0].click();
  await tick(15);
  assert.equal(document.querySelector('#pluginbody iframe.active'), alphaFrame);
  assert.equal(alphaFrame.hidden, false);
  assert.equal(betaFrame.hidden, true);
  assert.equal(openCount, 2, 'switching back reuses keep-alive iframe without re-opening');
});
