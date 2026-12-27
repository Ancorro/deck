const test = require('node:test');
const assert = require('node:assert/strict');
const { setupDom, load, tick, Ev } = require('./frontend_dom.cjs');

const shelf = { id: 'shelf', name: 'shelf', displayName: 'Review', builtin: true, enabled: true, hasUi: true, skills: [], rules: [] };
const app = (id, extra = {}) => ({
  id, name: id, displayName: id.toUpperCase(), enabled: true, hasUi: true, hasMcp: true, skills: [], rules: [], ...extra,
});

test('keep-alive safety: hidden frames blocked, stale opens ignored, remote disable prunes, warm skips offline/temp, peer isolation', async () => {
  let homePlugins = [shelf, app('alpha'), app('beta')];
  let peerPlugins = [app('alpha')];
  let peerSlowPromise = null;
  let resolveSlowBeta;
  const warmUrls = [];
  const { document, window } = setupDom({
    wide: true,
    fetch: (method, url) => {
      if (url === '/api/hosts') {
        return {
          hosts: [
            { name: 'home', current: true },
            { name: 'lab', url: 'https://lab.ts.net' },
            { name: 'offpeer', url: 'https://offpeer.ts.net' },
            { name: 'spot-1', temp: true },
          ],
          current: 'home',
        };
      }
      if (url === '/api/sessions/all') {
        return {
          sync: { rev: 1 },
          hosts: [
            { name: 'home', online: true, sessions: [] },
            { name: 'lab', online: true, sessions: [] },
            { name: 'offpeer', online: false, sessions: [] },
            { name: 'spot-1', online: true, sessions: [] },
          ],
        };
      }
      if (url === '/api/plugins') return { plugins: homePlugins };
      if (url === '/peer/lab/api/plugins') return peerSlowPromise || { plugins: peerPlugins };
      if (url === '/peer/spot-1/api/plugins') return { plugins: [app('spotui')] };
      if (url.endsWith('/api/plugins/warm')) {
        warmUrls.push(url);
        return { __status: 500, error: 'boom' };
      }
      if (url === '/api/plugins/alpha/open') return { server: 'srv', resourceUri: 'ui://alpha', htmlEtag: '"e1"', cached: false };
      if (url === '/peer/lab/api/plugins/alpha/open') return { server: 'srv', resourceUri: 'ui://alpha', htmlEtag: '"l1"', cached: false };
      if (url === '/api/plugins/beta/open') return new Promise((res) => { resolveSlowBeta = res; });
      return undefined;
    },
  });
  const { S } = await load('app/01-core.js');
  const pluginsJs = await load('app/13-plugins.js');
  await load('app/14-start.js');
  await tick(25);

  // ITEM-19: menu warm skips offline/temp peers and retains failure backoff.
  document.querySelector('#plugindropbtn').click();
  await tick(15);
  assert.deepEqual(warmUrls, ['/api/plugins/warm', '/peer/lab/api/plugins/warm']);
  document.querySelector('#plugindropbtn').click();
  await tick(15);
  assert.deepEqual(warmUrls, ['/api/plugins/warm', '/peer/lab/api/plugins/warm']);

  // Mount home alpha AND peer lab/alpha.
  document.querySelector('#plugindropbtn').click();
  document.querySelectorAll('#tabmenu .pluginmenuitem')[0].click();
  await tick(15);
  const alphaFrame = document.querySelector('#pluginbody iframe.active');
  assert.ok(alphaFrame && !alphaFrame.hidden);

  document.querySelector('#plugindropbtn').click();
  const labAlphaItem = [...document.querySelectorAll('#tabmenu .pluginmenuitem')]
    .find((b) => b.querySelector('.pluginmenuhost')?.textContent === 'lab');
  assert.ok(labAlphaItem);
  labAlphaItem.click();
  await tick(15);
  const labAlphaFrame = document.querySelector('#pluginbody iframe.active');
  assert.ok(labAlphaFrame && labAlphaFrame !== alphaFrame);

  // ITEM-17: start slow open for home beta, switch back to cached home alpha -> slow beta must NOT overwrite alpha.
  document.querySelector('#plugindropbtn').click();
  document.querySelectorAll('#tabmenu .pluginmenuitem')[1].click();
  await tick(10);
  pluginsJs.enterPlugin('alpha');
  await tick(10);
  resolveSlowBeta?.({ server: 'srv', resourceUri: 'ui://beta', htmlEtag: '"e2"', cached: false });
  await tick(15);
  assert.equal(document.querySelector('#pluginbody iframe.active'), alphaFrame);

  // ITEM-16: after leavePlugin(), hidden alpha iframe cannot run ui/message.
  pluginsJs.leavePlugin();
  const box = document.querySelector('#msg');
  box.value = 'keep-me';
  alphaFrame.contentWindow = { postMessage: () => {} };
  window.dispatchEvent(new Ev('message', {
    data: { jsonrpc: '2.0', id: 1, method: 'ui/message', params: { content: [{ type: 'text', text: '/evil' }] } },
    source: alphaFrame.contentWindow,
  }));
  assert.equal(box.value, 'keep-me');
  assert.equal(S.pane.k !== 'none' || box.value === 'keep-me', true);

  // ITEM-40: disabling home alpha while lab peer is slow MUST prune home alpha AND keep lab/alpha alive!
  let resolvePeer;
  peerSlowPromise = new Promise((res) => { resolvePeer = res; });
  homePlugins = [shelf, app('alpha', { enabled: false }), app('beta')];
  const loading = pluginsJs.loadPlugins();
  await tick(15);
  const framesAfterHome = document.querySelectorAll('#pluginbody iframe');
  assert.equal(framesAfterHome.length, 1, 'home alpha pruned, lab/alpha preserved while peer pending');
  assert.equal(framesAfterHome[0], labAlphaFrame);
  resolvePeer({ plugins: peerPlugins });
  await loading;
  await tick(10);
  assert.equal(document.querySelectorAll('#pluginbody iframe').length, 1);

  // Remote disable on lab peer removes lab/alpha cleanly.
  peerSlowPromise = null;
  peerPlugins = [app('alpha', { enabled: false })];
  await pluginsJs.loadPlugins();
  await tick(10);
  assert.equal(document.querySelectorAll('#pluginbody iframe').length, 0);
});
