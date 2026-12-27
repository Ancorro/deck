const test = require('node:test');
const assert = require('node:assert/strict');
const { setupDom, load, tick, Ev } = require('./frontend_dom.cjs');

test('Hosts dialog connects, tests, guards inputs, clears stale fields, and removes linked hosts', async () => {
  const calls = [];
  let hostRows = [{ name: 'pc', current: true, aka: 'Desktop' }];
  let testReply = { ok: false, code: 'unreachable', error: 'Could not verify host' };
  const dom = setupDom({
    wide: true,
    coarse: false,
    fetch: (method, url, body) => {
      calls.push({ method, url, body });
      if (url === '/api/hosts') return { hosts: hostRows, current: 'pc' };
      if (url === '/api/settings') return { agents: ['claude'], hosting: true };
      if (url === '/api/sessions/all') return { hosts: [{ name: 'pc', online: true, sessions: [] }], sync: { rev: 1 } };
      if (url === '/api/hosts/test') return testReply;
      if (url === '/api/hosts/join-info') {
        return {
          name: 'pc', connect_link: 'deck-host://?name=pc', has_key: true,
          commands: body?.include_key ? { unix: 'umask 077', windows: 'icacls.exe' } : {},
        };
      }
      if (url === '/api/linked-hosts' && method === 'POST') {
        hostRows = [...hostRows, { name: body.name, url: body.url, aka: body.aka, linked: true, via: 'tailscale' }];
        return { ok: true, host: body };
      }
      if (url === '/api/linked-hosts/office-pc' && method === 'DELETE') {
        hostRows = hostRows.filter((x) => x.name !== 'office-pc');
        return { ok: true, removed: true };
      }
      return undefined;
    },
  });
  const { document } = dom;
  const meta = document.createElement('meta');
  meta.setAttribute('name', 'deck-host');
  meta.setAttribute('content', 'pc');
  meta.content = 'pc';
  document.head.append(meta);
  await load('app/14-start.js');
  await tick(30);
  // Hosts button is visible without tempLauncher().
  assert.equal(document.getElementById('settemprow').hidden, false);
  const { openTempHosts } = await load('app/18-temphosts.js');
  openTempHosts('connect');
  await tick(20);

  // ITEM-21: replacing a dual deck-host:// link with a single URL clears stale hidden fields & auto-filled name.
  const addr = document.getElementById('hostconnectaddr');
  const name = document.getElementById('hostconnectname');
  addr.value = `deck-host://?name=oldbox&url=https://oldbox.ts.net&iroh=${'a'.repeat(64)}`;
  addr.dispatchEvent(new Ev('input'));
  assert.equal(name.value, 'oldbox');
  assert.equal(document.getElementById('hostconnectiroh').value, 'a'.repeat(64));

  addr.value = 'https://office-pc.example.ts.net:8787';
  addr.dispatchEvent(new Ev('input'));
  assert.equal(name.value, 'office-pc');
  assert.equal(document.getElementById('hostconnectiroh').value, '');
  assert.equal(document.getElementById('hostconnecturl').value, 'https://office-pc.example.ts.net:8787');

  // Failed test shows error (no "Add anyway" force button).
  assert.equal(document.getElementById('hostforcebtn'), null);
  document.getElementById('hosttestbtn').click();
  await tick(20);
  assert.match(document.getElementById('hostconnectmsg').textContent, /Could not verify host/);

  // Editing clears error message (ITEM-22).
  document.getElementById('hostaddform').dispatchEvent(new Ev('input'));
  assert.equal(document.getElementById('hostconnectmsg').hidden, true);

  // Successful test + connect works.
  testReply = { ok: true, via: 'url' };
  document.getElementById('hostaddform').dispatchEvent(new Ev('submit'));
  await tick(30);
  assert.ok(calls.some((c) => c.method === 'POST' && c.url === '/api/linked-hosts' && c.body?.name === 'office-pc'));
  assert.match(document.getElementById('hostsconnectedlist').textContent, /office-pc/);

  // ITEM-9: copy join command requests include_key: true, copy link does not.
  document.getElementById('hostcopylink').click();
  document.getElementById('hostcopyjoin').click();
  await tick(20);
  const joinCalls = calls.filter((c) => c.url === '/api/hosts/join-info');
  assert.deepEqual(joinCalls.map((c) => Boolean(c.body?.include_key)), [false, true]);

  // Remove linked host works cleanly.
  const rmBtn = [...document.querySelectorAll('#hostsconnectedlist button')].find((b) => b.textContent === 'Remove');
  assert.ok(rmBtn);
  rmBtn.click();
  rmBtn.click();
  await tick(20);
  assert.ok(calls.some((c) => c.method === 'DELETE' && c.url === '/api/linked-hosts/office-pc'));
});
