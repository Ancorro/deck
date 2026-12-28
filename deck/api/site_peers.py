import asyncio
import hmac
import html
import json
import os
import posixpath
import re
import tarfile
import time
import urllib.parse
from typing import Any, cast

import aiohttp
from aiohttp import web

from ..core import auth, config, store
from ..hosts import host_list, links, site
from . import assets, host_only, host_proof, identity, live, read_json_obj, ws_close_timeout, ws_pipe

PEER_WANTED = 20
PEER_POLL = 5
PEER_FRESH = 15
PEER_MISSES = 3
_PEER_INTERNAL = re.compile(
    r"^api/(site/(role|snapshot|replay|verify)|move-in|sessions/peer|logins/apply|"
    r"hosts/(test|join-info)|linked-hosts|mirror/(ticket|sites))(/|$)"
)
_VERIFY_NONCE = re.compile(r"[0-9a-f]{32,64}")
_VERIFY_PROOF = re.compile(r"[0-9a-f]{64}")
_VERIFY_RATE: dict[str, list[float]] = {}
_VERIFY_WINDOW = 60.0
_VERIFY_MAX = 10


def _verify_rate_limited(remote: str) -> bool:
    now = time.monotonic()
    cutoff = now - _VERIFY_WINDOW
    if len(_VERIFY_RATE) >= 256:
        for k in [k for k, ts in _VERIFY_RATE.items() if not ts or ts[-1] < cutoff]:
            _VERIFY_RATE.pop(k, None)
        while len(_VERIFY_RATE) >= 256:
            _VERIFY_RATE.pop(next(iter(_VERIFY_RATE)))
    hits = [t for t in _VERIFY_RATE.get(remote, []) if t >= cutoff]
    if len(hits) >= _VERIFY_MAX:
        _VERIFY_RATE[remote] = hits
        return True
    hits.append(now)
    _VERIFY_RATE[remote] = hits
    return False


async def get_all_sessions(request: web.Request) -> web.Response:
    request.app["peerstate"]["wanted"] = time.time()
    return web.json_response(await live.all_sessions(request.app, live.local(request.app)))


async def refresh_peer(app: web.Application, h: dict[str, Any]) -> None:
    name = str(h["name"])
    seen = cast(dict[str, dict[str, Any]], app["peerstate"]["seen"])
    try:
        async with app["peer_http"].get(host_list.peer_url(h, "/api/sessions"), timeout=aiohttp.ClientTimeout(total=4),
                                        headers=auth.host_headers(), allow_redirects=False) as r:
            if r.status == 200:
                got = await r.json()
                old = seen.get(name, {})
                if old.get("sessions") != got or old.get("online") is not True:
                    live.notify(app)
                seen[name] = {"online": True, "sessions": got, "misses": 0}
                return
    except (TimeoutError, aiohttp.ClientError, OSError, ValueError):
        pass
    old = seen.get(name, {})
    misses = int(old.get("misses", 0)) + 1
    if misses == PEER_MISSES:
        live.notify(app)
    seen[name] = {"online": False if misses >= PEER_MISSES else old.get("online"),
                  "sessions": old.get("sessions", []), "misses": misses}


async def peers_loop(app: web.Application) -> None:
    while True:
        try:
            if time.time() - app["peerstate"]["wanted"] < PEER_WANTED and auth.host_key():
                now = time.time()
                pushed = cast(dict[str, float], app["peerstate"]["pushed"])
                peers = await asyncio.to_thread(host_list.peers)
                stale = [h for h in peers if now - pushed.get(h["name"], 0) >= PEER_FRESH]
                if stale:
                    await asyncio.gather(*(refresh_peer(app, h) for h in stale))
        except (OSError, aiohttp.ClientError, TimeoutError, RuntimeError, ValueError, KeyError, TypeError) as e:
            print(f"peers: {e!r}", flush=True)
        await asyncio.sleep(PEER_POLL)


def _resolve_peer_target(request: web.Request, peers: list[dict[str, Any]]) -> tuple[dict[str, Any], str]:
    parts = request.rel_url.raw_path.split("/", 3)
    tail = parts[3] if len(parts) > 3 else ""
    decoded = urllib.parse.unquote(tail)
    segs = decoded.split("/")
    if "\\" in decoded or "\x00" in decoded or "//" in decoded or decoded.startswith("/") or any(s in (".", "..") for s in segs):
        raise web.HTTPNotFound()
    norm = posixpath.normpath(decoded)
    peer = next((h for h in peers if h["name"] == request.match_info["host"]), None)
    if not peer or not tail.startswith(("api/", "ws/", "vnc/")) or not norm.startswith(("api/", "ws/", "vnc/")):
        raise web.HTTPNotFound()
    if _PEER_INTERNAL.match(norm):
        raise web.HTTPForbidden()
    if tail.startswith("vnc/") and request.headers.get("Upgrade", "").lower() != "websocket":
        raise web.HTTPNotFound()
    return peer, tail


async def _proxy_ws(request: web.Request, base: str, tail: str, headers: dict[str, str]) -> web.WebSocketResponse:
    url = re.sub(r"^http", "ws", base) + "/" + tail
    protos = tuple(p.strip() for p in request.headers.get("Sec-WebSocket-Protocol", "").split(",") if p.strip())
    try:
        up = await request.app["peer_http"].ws_connect(
            url, params=request.query, headers=headers, heartbeat=25, max_msg_size=0, compress=15,
            timeout=ws_close_timeout(5), **({"protocols": protos} if protos else {}),
        )
    except (TimeoutError, aiohttp.ClientError, OSError):
        raise web.HTTPBadGateway(text=f"{request.match_info['host']} is offline") from None
    ws = web.WebSocketResponse(heartbeat=25, max_msg_size=0, protocols=(up.protocol,) if up.protocol else ())
    await ws.prepare(request)
    return await ws_pipe(ws, up)


async def _mint_peer_mirror(
    request: web.Request,
    peer: dict[str, Any],
    port: int,
    path: str,
) -> tuple[int, dict[str, Any]]:
    if peer.get("via") != "iroh":
        return 502, {"error": "peer mirror requires an active iroh route"}
    peer_base = host_list.peer_url(peer, "")
    parsed = urllib.parse.urlsplit(peer_base)
    if parsed.hostname != "127.0.0.1" or not parsed.port:
        return 502, {"error": "peer mirror requires a local iroh tunnel port"}
    if request.get("device") is not None:
        ticket_body: dict[str, Any] = {
            "port": port,
            "path": path,
            "device_token": request.cookies.get(auth.COOKIE, ""),
            "local_caller": False,
        }
    elif identity.is_local(request):
        ticket_body = {"port": port, "path": path, "device_token": "", "local_caller": True}
    else:
        return 403, {"error": "authentication required"}
    try:
        async with request.app["peer_http"].post(
            f"{peer_base}/api/mirror/ticket",
            json=ticket_body,
            headers=auth.host_headers(),
            allow_redirects=False,
            timeout=aiohttp.ClientTimeout(total=8, sock_connect=3),
        ) as r:
            payload = store.as_dict(await r.json(content_type=None))
            if r.status != 200 or not isinstance(payload.get("enter"), str):
                return r.status, {"error": str(payload.get("error") or "ticket rejected")}
            return 200, {
                "enter": payload["enter"],
                "where": str(parsed.port),
                "peerKey": str(peer.get("iroh") or ""),
            }
    except (TimeoutError, aiohttp.ClientError, OSError, ValueError):
        return 502, {"error": f"{peer['name']} is offline"}


async def _rewrite_peer_plugin_open(
    request: web.Request,
    peer: dict[str, Any],
    body: bytes,
) -> bytes:
    try:
        doc = json.loads(body)
    except ValueError:
        return body
    if not isinstance(doc, dict):
        return body
    webapp = cast(dict[str, Any], doc).get("webApp")
    if not isinstance(webapp, dict):
        return body
    m_spec = cast(dict[str, Any], webapp).pop("mirror", None)
    if isinstance(m_spec, dict) and peer.get("via") == "iroh":
        m_dict = cast(dict[str, Any], m_spec)
        mport = m_dict.get("port")
        mpath = str(m_dict.get("path") or "/")
        if isinstance(mport, int) and not isinstance(mport, bool):
            code, minted = await _mint_peer_mirror(request, peer, mport, mpath)
            if code == 200:
                enter, where = minted["enter"], minted["where"]
                ext_url = f"/peer/{urllib.parse.quote(str(peer['name']), safe='')}/mirror/{mport}{mpath}"
                cast(dict[str, Any], doc)["webApp"] = {
                    "url": f"http://s{mport}.localhost:{where}{enter}",
                    "origin": f"http://s{mport}.localhost:{where}",
                    "externalUrl": ext_url,
                    "peerKey": minted["peerKey"],
                    "mirrorPort": mport,
                    "enterPath": enter,
                }
    return json.dumps(doc).encode("utf-8")


async def peer_mirror_list(request: web.Request) -> web.Response:
    peers = await asyncio.to_thread(host_list.peers)
    peer = next((h for h in peers if h["name"] == request.match_info["host"]), None)
    if not peer or not peer.get("url"):
        raise web.HTTPNotFound()
    try:
        async with request.app["peer_http"].get(
            host_list.peer_url(peer, "/api/mirror/sites"),
            headers=auth.host_headers(),
            allow_redirects=False,
            timeout=aiohttp.ClientTimeout(total=8, sock_connect=3),
        ) as r:
            if r.status != 200:
                return web.Response(status=502, text=f"{peer['name']} did not list sites")
            data = store.as_dict(await r.json(content_type=None))
    except (TimeoutError, aiohttp.ClientError, OSError, ValueError):
        return web.Response(status=502, text=f"{peer['name']} is offline")
    sites_map = store.as_dict(data.get("sites"))
    rows: list[str] = []
    for port_s, raw in sorted(sites_map.items(), key=lambda kv: int(kv[0]) if str(kv[0]).isdigit() else 0):
        s = store.as_dict(raw)
        mounts = store.as_dict(s.get("mounts"))
        mount = min(mounts, key=len) if mounts else "/"
        label = html.escape(str(s.get("name") or f"{peer['name']}:{port_s}"))
        rows.append(
            f"<li><a href='/peer/{html.escape(str(peer['name']))}/mirror/{html.escape(str(port_s))}{html.escape(mount)}'>"
            f"{label}</a></li>"
        )
    title = html.escape(f"{peer.get('aka') or peer['name']} sites over iroh")
    body = (
        "<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
        f"<title>{title}</title><style>body{{font:16px system-ui;max-width:40rem;margin:2rem auto;"
        "padding:0 1rem;color-scheme:light dark}li{margin:.6rem 0}</style>"
        f"<h1>{title}</h1><ul><li><a href='/'>Deck</a></li>{''.join(rows)}</ul>"
    )
    return web.Response(content_type="text/html", text=body, headers={"Cache-Control": "no-store"})


async def peer_mirror_open(request: web.Request) -> web.Response:
    peers = await asyncio.to_thread(host_list.peers)
    peer = next((h for h in peers if h["name"] == request.match_info["host"]), None)
    if not peer or not peer.get("url"):
        raise web.HTTPNotFound()
    port = int(request.match_info["port"])
    parts = request.rel_url.raw_path.split("/", 5)
    raw_tail = parts[5] if len(parts) > 5 else ""
    want_json = request.query.get("_deck_format") == "json"
    query = request.rel_url.without_query_params("again", "_deck_format").raw_query_string
    path = "/" + raw_tail.lstrip("/") + (f"?{query}" if query else "")
    code, minted = await _mint_peer_mirror(request, peer, port, path)
    if code != 200:
        msg = html.escape(str(minted.get("error") or "site unavailable"))
        return web.Response(status=code if code in (403, 404) else 502, text=msg, content_type="text/plain")
    origin = f"http://s{port}.localhost:{minted['where']}"
    target_url = f"{origin}{minted['enter']}"
    if want_json:
        return web.json_response(
            {
                "url": target_url,
                "origin": origin,
                "mirrorPort": port,
                "enterPath": minted["enter"],
                "peerKey": minted["peerKey"],
            },
            headers={"Cache-Control": "no-store"},
        )
    raise web.HTTPFound(target_url, headers={"Cache-Control": "no-store"})


async def _finish_peer_proxy(
    request: web.Request,
    peer: dict[str, Any],
    tail: str,
    status: int,
    body: bytes,
    ctype: str,
    extra_headers: dict[str, str],
) -> web.Response:
    if request.method == "POST" and status == 200 and re.fullmatch(r"api/plugins/[^/]+/open", tail):
        body = await _rewrite_peer_plugin_open(request, peer, body)
    if request.method != "GET" and not tail.startswith("api/plugins/"):
        task = asyncio.get_running_loop().create_task(refresh_peer(request.app, peer))
        if (bg := request.app.get("bg_tasks")) is not None:
            bg.add(task)
            task.add_done_callback(bg.discard)
    return web.Response(status=status, body=body,
                        headers={"Content-Type": ctype, "X-Deck-Assets": assets.assets_version(), **extra_headers})


async def peer_proxy(request: web.Request) -> web.StreamResponse:
    peers = await asyncio.to_thread(host_list.peers)
    peer, tail = _resolve_peer_target(request, peers)
    base = host_list.peer_url(peer, "")
    headers = {**auth.host_headers(), "X-Deck-Device": await identity.asender(request), "X-Deck-Proxy": "1"}
    if request.headers.get("Upgrade", "").lower() == "websocket":
        return await _proxy_ws(request, base, tail, headers)
    if request.content_type and request.can_read_body:
        headers["Content-Type"] = request.headers["Content-Type"]
    for hname in ("If-None-Match", "If-Modified-Since"):
        if hname in request.headers:
            headers[hname] = request.headers[hname]
    fast_get = request.method == "GET" and tail in (
        "api/settings", "api/sessions", "api/hosts", "api/transcribe/models", "api/flowspec/workflows", "api/plugins",
    )
    req_timeout = (aiohttp.ClientTimeout(total=12, sock_connect=4) if fast_get
                   else aiohttp.ClientTimeout(total=150, sock_connect=5))
    try:
        async with request.app["peer_http"].request(
            request.method, f"{base}/{tail}", params=request.query, data=await request.read() or None,
            headers=headers, timeout=req_timeout, allow_redirects=False,
        ) as r:
            status = r.status
            extra_headers = {k: r.headers[k] for k in ("Content-Disposition", "X-Content-Type-Options",
                                                       "Content-Security-Policy", "Cache-Control", "ETag") if k in r.headers}
            xfo = r.headers.get("X-Frame-Options", "")
            if xfo.upper() in ("SAMEORIGIN", "DENY"):
                extra_headers["X-Frame-Options"] = xfo
            if status == 304:
                return web.Response(status=304, headers={"X-Deck-Assets": assets.assets_version(), **extra_headers})
            body, ctype = await r.read(), r.headers.get("Content-Type", "application/json")
    except (TimeoutError, aiohttp.ClientError, OSError):
        return web.json_response({"error": f"{request.match_info['host']} is offline"}, status=502)
    return await _finish_peer_proxy(request, peer, tail, status, body, ctype, extra_headers)


async def site_role(request: web.Request) -> web.Response:
    host_only(request)
    return web.json_response(await asyncio.to_thread(site.status))


async def site_info(_request: web.Request) -> web.Response:
    def _build() -> dict[str, Any]:
        hosts_list = host_list.hosts()["hosts"]
        w = site.writer(hosts_list) or {}
        return {**site.status(hosts_list), "writer_url": w.get("web") or w.get("url", ""), "me": config.HOST_NAME}
    return web.json_response(await asyncio.to_thread(_build))


def _verify_fail(status: int = 403, msg: str = "verification failed") -> web.Response:
    return web.json_response({"error": msg}, status=status, headers={"Cache-Control": "no-store"})


def _own_url_bindings() -> set[str]:
    out: set[str] = set()
    me = config.HOST_NAME.lower()
    for name, info in host_list.inventory().items():
        if name.lower() == me and isinstance(raw := info.get("deck_url"), str) and raw:
            parts = urllib.parse.urlsplit(raw.strip())
            if parts.scheme == "https" and parts.netloc and "@" not in parts.netloc:
                out.add(host_proof.canonical_url_binding(parts.netloc))
    for raw in os.environ.get("DECK_ORIGINS", "").split(","):
        parts = urllib.parse.urlsplit(raw.strip())
        if parts.scheme == "https" and parts.netloc and "@" not in parts.netloc:
            out.add(host_proof.canonical_url_binding(parts.netloc))
    return out


async def _verify_binding(request: web.Request, channel: Any) -> str | None:
    if channel == "iroh":
        if not identity.via_tunnel(request):
            return None
        my_iroh = (await asyncio.to_thread(links.iroh_id)).strip().lower()
        return f"iroh:{my_iroh}" if my_iroh else None
    if channel == "url":
        if identity.via_tunnel(request):
            return None
        binding = host_proof.canonical_url_binding(request.host)
        return binding if binding in await asyncio.to_thread(_own_url_bindings) else None
    return None


def _verify_rate_key(request: web.Request) -> str:
    remote = str(request.remote or "")
    if identity.via_tunnel(request):
        return "tunnel"
    if remote in ("127.0.0.1", "::1"):
        xff = request.headers.get("X-Forwarded-For", "")
        hop = xff.split(",")[-1].strip()[:64] if xff else ""
        if hop:
            return f"proxy:{hop}"
        ts_user = request.headers.get("Tailscale-User-Login", "").strip()[:64]
        if ts_user:
            return f"ts:{ts_user}"
        return f"local:{remote}"
    return f"direct:{remote}"


async def site_verify(request: web.Request) -> web.Response:
    if config.TEMP or request.headers.get("X-Deck-Proxy"):
        return _verify_fail()
    if _verify_rate_limited(_verify_rate_key(request)):
        return _verify_fail(429, "too many verification attempts")
    try:
        body = await read_json_obj(request)
    except web.HTTPException:
        return _verify_fail()
    nonce, cproof, channel = body.get("nonce"), body.get("client_proof"), body.get("channel")
    if not (isinstance(nonce, str) and _VERIFY_NONCE.fullmatch(nonce)
            and isinstance(cproof, str) and _VERIFY_PROOF.fullmatch(cproof)):
        return _verify_fail()
    binding = await _verify_binding(request, channel)
    key = await asyncio.to_thread(auth.host_key)
    if not binding or not key or not hmac.compare_digest(cproof, host_proof.client_proof(key, nonce, binding)):
        return _verify_fail()
    return web.json_response(
        {"ok": True, "proof": host_proof.server_proof(key, nonce, binding)},
        headers={"Cache-Control": "no-store"},
    )


async def site_snapshot(request: web.Request) -> web.Response:
    host_only(request)
    if request.method == "POST":
        if site.role() == "writer":
            return web.json_response({"error": "this node is the writer", "rev": site.rev()}, status=409)
        try:
            r = await asyncio.to_thread(site.restore, await request.read())
        except (ValueError, tarfile.TarError) as e:
            return web.json_response({"error": str(e)}, status=400)
        live.notify(request.app)
        return web.json_response({"rev": r})
    return web.Response(body=await asyncio.to_thread(site.snapshot), content_type="application/gzip")


async def site_replay(request: web.Request) -> web.Response:
    host_only(request)
    if site.role() != "writer":
        return web.json_response({"error": "not the writer"}, status=409)
    try:
        replayed = await asyncio.to_thread(site.replay_tar, await request.read())
    except (ValueError, tarfile.TarError) as e:
        return web.json_response({"error": str(e)}, status=400)
    return web.json_response({"replayed": replayed})


def routes() -> list[web.RouteDef]:
    return [
        web.get("/api/site", site_info),
        web.get("/api/site/role", site_role),
        web.post("/api/site/verify", site_verify),
        web.get("/api/site/snapshot", site_snapshot),
        web.post("/api/site/snapshot", site_snapshot),
        web.post("/api/site/replay", site_replay),
        web.get("/api/sessions/all", get_all_sessions),
        web.get("/peer/{host}/mirror", peer_mirror_list),
        web.get("/peer/{host}/mirror/", peer_mirror_list),
        web.get(r"/peer/{host}/mirror/{port:\d{1,5}}", peer_mirror_open),
        web.get(r"/peer/{host}/mirror/{port:\d{1,5}}/{tail:.*}", peer_mirror_open),
        web.route("*", "/peer/{host}", peer_proxy),
        web.route("*", "/peer/{host}/{tail:.*}", peer_proxy),
    ]
