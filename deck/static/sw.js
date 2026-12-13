// @ts-check
// Deck offline copy: network first, cache as fallback. Keeps the app shell so a phone can still open Deck with no
// connection. Live data (sessions, terminals) and the APK download are never cached.
const CACHE = "deck-offline-v3";
// Another site's files never change at their address (pinned CDN versions with SRI hashes, Google Fonts): from the
// cache at once, the network only on a miss (user: "restarting app too slow"; over iroh each was a round trip first)
/** @param {URL} url */
const FIXED = (url) => url.origin !== location.origin && /^(cdn\.jsdelivr\.net|fonts\.(googleapis|gstatic)\.com|unpkg\.com|cdnjs\.cloudflare\.com)$/.test(url.hostname);
/** @param {URL} url */
const KEEP = (url) => FIXED(url) || (url.origin === location.origin
  && (url.pathname === "/" || (url.pathname.startsWith("/static/") && url.pathname !== "/static/deck.apk")));

/** @param {object} g @returns {SwScope} */
function workerScope(g) {
  if (!("skipWaiting" in g)) throw Error("sw.js runs only as a service worker");
  return /** @type {SwScope} */ (g);
}
const sw = workerScope(self);

/** @param {Cache} cache @param {Request} request @param {URL} url */
function matchCache(cache, request, url) {
  return cache.match(request, { ignoreSearch: url.origin === location.origin && url.pathname.startsWith("/static/") });
}

// A new ?v= of a static file replaces the old copies; a new app boot file replaces every older app file.
/** @param {Cache} cache @param {URL} url */
async function pruneStatic(cache, url) {
  if (url.origin !== location.origin || !url.pathname.startsWith("/static/") || !url.search) return;
  for (const k of await cache.keys()) if (isStale(new URL(k.url), url)) await cache.delete(k);
}
/** @param {URL} u a cached address @param {URL} url the address just fetched */
function isStale(u, url) {
  if (u.origin !== location.origin) return false;
  const appBoot = url.pathname === "/static/app/14-start.js";
  if (appBoot && u.pathname.startsWith("/static/app/") && u.pathname !== url.pathname) return true;
  return u.pathname === url.pathname && u.search !== url.search;
}

async function dropOldCaches() {
  for (const k of await caches.keys()) if (k !== CACHE) await caches.delete(k);
}

/** @param {Request} request @param {URL} url */
async function answer(request, url) {
  const cache = await caches.open(CACHE);
  const fixed = FIXED(url) ? await cache.match(request) : undefined;
  if (fixed) return fixed;
  try {
    const res = await fetch(request);
    if (res.ok && res.status === 200) {
      cache.put(request, res.clone()).catch((e) => console.warn("deck offline copy: not saved", e));
      pruneStatic(cache, url).catch((e) => console.warn("deck offline copy: old copies kept", e));
    } else if (res.status >= 500) {
      return (await matchCache(cache, request, url)) ?? res;
    }
    return res;
  } catch (err) {
    const hit = await matchCache(cache, request, url);
    if (hit) return hit;
    throw err;
  }
}

sw.addEventListener("install", () => void sw.skipWaiting());
sw.addEventListener("activate", (e) => e.waitUntil(Promise.all([sw.clients.claim(), dropOldCaches()])));
sw.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || !KEEP(url)) return;
  e.respondWith(answer(e.request, url));
});
