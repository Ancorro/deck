"""Site snapshot replication routes, all-hosts sessions list, and /peer proxy."""
import asyncio
import posixpath
import re
import tarfile
import time
import urllib.parse

from aiohttp import web

from .. import auth, config, settings, site
from . import access, bad_request, host, host_only, read_json_obj, sessions, ws_pipe

PEER_WANTED = 20
PEER_POLL = 5
PEER_FRESH = 15
PEER_MISSES = 3


async def site_role(request):
    host_only(request)
    return web.json_response(site.status())


async def site_info(_):
    w = site.writer() or {}
    return web.json_response({**site.status(), "writer_url": w.get("web") or w.get("url", ""), "me": config.HOST_NAME})


async def site_snapshot(request):
    host_only(request)
    if request.method == "POST":
        if site.role() == "writer":
            return web.json_response({"error": "this node is the writer", "rev": site.rev()}, status=409)
        try:
            rev = await asyncio.to_thread(site.restore, await request.read())
        except (ValueError, tarfile.TarError) as e:
            return bad_request(e)
        return web.json_response({"rev": rev})
    return web.Response(body=await asyncio.to_thread(site.snapshot), content_type="application/gzip")


async def site_replay(request):
    host_only(request)
    if site.role() != "writer":
        return web.json_response({"error": "not the writer"}, status=409)
    if (request.content_type or "").lower() == "application/gzip":
        try:
            replayed = await asyncio.to_thread(site.replay_tar, await request.read())
        except (ValueError, tarfile.TarError) as e:
            return bad_request(e)
        return web.json_response({"replayed": replayed})
    body = await read_json_obj(request)
    entries = body.get("entries", [])
    if not isinstance(entries, list):
        return bad_request("entries must be a list")
    try:
        return web.json_response({"replayed": await asyncio.to_thread(site.replay, entries)})
    except ValueError as e:
        return bad_request(e)


async def all_sessions(app, local_list: list) -> dict:
    seen = app["peerstate"]["seen"]
    out = [{"name": h["name"], "online": True, "sessions": local_list} if h["current"] else
           {"name": h["name"], **seen.get(h["name"], {"online": None, "sessions": []})} for h in settings.hosts()["hosts"]]
    for name in site.nodes():
        if not any(h["name"] == name for h in out) and name != config.HOST_NAME:
            out.append({"name": name, "online": False, "sessions": seen.get(name, {}).get("sessions", [])})
    if not any(h["name"] == config.HOST_NAME for h in out):
        out.insert(0, {"name": config.HOST_NAME, "online": True, "sessions": local_list})
    return {"current": config.HOST_NAME, "hosts": out, "sync": {"rev": site.rev(), "role": site.role()},
            "site": site.status()}


async def get_all_sessions(request):
    request.app["peerstate"]["wanted"] = time.time()
    return web.json_response(await all_sessions(request.app, sessions.local(request.app)))


async def refresh_peer(app, h: dict) -> None:
    import aiohttp
    try:
        async with app["peer_http"].get(h["url"].rstrip("/") + "/api/sessions", timeout=aiohttp.ClientTimeout(total=4),
                                        headers={"Authorization": f"Bearer {auth.host_key()}"}) as r:
            if r.status == 200:
                got = await r.json()
                old = app["peerstate"]["seen"].get(h["name"], {})
                if old.get("sessions") != got or old.get("online") is not True:
                    app["peerstate"]["changed"] = time.time()
                    if "livestate" in app and "notify" in app["livestate"]:
                        app["livestate"]["notify"].set()
                app["peerstate"]["seen"][h["name"]] = {"online": True, "sessions": got, "misses": 0}
                return
    except (TimeoutError, aiohttp.ClientError, OSError, ValueError):
        pass
    old = app["peerstate"]["seen"].get(h["name"], {})
    misses = old.get("misses", 0) + 1
    if misses == PEER_MISSES:
        app["peerstate"]["changed"] = time.time()
        if "livestate" in app and "notify" in app["livestate"]:
            app["livestate"]["notify"].set()
    app["peerstate"]["seen"][h["name"]] = {"online": False if misses >= PEER_MISSES else old.get("online"),
                                           "sessions": old.get("sessions", []), "misses": misses}


async def peers_loop(app):
    while True:
        if time.time() - app["peerstate"]["wanted"] < PEER_WANTED and auth.host_key():
            now = time.time()
            pushed = app["peerstate"].get("pushed") or {}
            stale = [h for h in settings.hosts()["hosts"] if not h["current"] and now - pushed.get(h["name"], 0) >= PEER_FRESH]
            if stale:
                await asyncio.gather(*(refresh_peer(app, h) for h in stale))
        await asyncio.sleep(PEER_POLL)


_PEER_INTERNAL = re.compile(r"^api/(site/(role|snapshot|replay)|move-in|sessions/peer)(/|$)")


async def peer_proxy(request):
    import aiohttp
    parts = request.rel_url.raw_path.split("/", 3)
    tail = parts[3] if len(parts) > 3 else ""
    decoded = urllib.parse.unquote(tail)
    segs = decoded.split("/")
    if "\\" in decoded or "\x00" in decoded or "//" in decoded or decoded.startswith("/") or any(s in (".", "..") for s in segs):
        raise web.HTTPNotFound()
    norm = posixpath.normpath(decoded)
    peer = next((h for h in settings.hosts()["hosts"] if h["name"] == request.match_info["host"] and not h["current"]), None)
    if not peer or not tail.startswith(("api/", "ws/", "vnc/")) or not norm.startswith(("api/", "ws/", "vnc/")):
        raise web.HTTPNotFound()
    if _PEER_INTERNAL.match(norm):
        raise web.HTTPForbidden()
    if tail.startswith("vnc/") and request.headers.get("Upgrade", "").lower() != "websocket":
        raise web.HTTPNotFound()
    base, key = peer["url"].rstrip("/"), auth.host_key()
    headers = {"Authorization": f"Bearer {key}", "X-Deck-Device": await access.asender(request), "X-Deck-Proxy": "1"}
    if request.headers.get("Upgrade", "").lower() == "websocket":
        url = re.sub(r"^http", "ws", base) + "/" + tail
        raw_protos = request.headers.get("Sec-WebSocket-Protocol", "")
        protos = tuple(p.strip() for p in raw_protos.split(",") if p.strip())
        try:
            timeout = aiohttp.ClientWSTimeout(ws_close=5) if hasattr(aiohttp, "ClientWSTimeout") else 5
            up = await request.app["peer_http"].ws_connect(url, params=request.query, headers=headers, heartbeat=25,
                                                           max_msg_size=0, timeout=timeout,
                                                           **({"protocols": protos} if protos else {}))
        except (TimeoutError, aiohttp.ClientError, OSError):
            raise web.HTTPBadGateway(text=f"{request.match_info['host']} is offline") from None
        ws = web.WebSocketResponse(heartbeat=25, max_msg_size=0,
                                   **({"protocols": (up.protocol,)} if up.protocol else {}))
        await ws.prepare(request)
        return await ws_pipe(ws, up)
    if request.content_type and request.can_read_body:
        headers["Content-Type"] = request.headers["Content-Type"]
    try:
        async with request.app["peer_http"].request(request.method, f"{base}/{tail}", params=request.query,
                                                    data=await request.read() or None, headers=headers,
                                                    timeout=aiohttp.ClientTimeout(total=150, sock_connect=5)) as r:
            body, ctype = await r.read(), r.headers.get("Content-Type", "application/json")
            status = r.status
            extra_headers = {k: r.headers[k] for k in ("Content-Disposition", "X-Content-Type-Options",
                                                       "Content-Security-Policy", "Cache-Control") if k in r.headers}
            xfo = r.headers.get("X-Frame-Options", "")
            if xfo.upper() in ("SAMEORIGIN", "DENY"):
                extra_headers["X-Frame-Options"] = xfo
    except (TimeoutError, aiohttp.ClientError, OSError):
        return web.json_response({"error": f"{request.match_info['host']} is offline"}, status=502)
    if request.method != "GET":
        await refresh_peer(request.app, peer)
    return web.Response(status=status, body=body,
                        headers={"Content-Type": ctype, "X-Deck-Assets": host.assets_version(), **extra_headers})


def routes() -> list:
    return [
        web.get("/api/site", site_info),
        web.get("/api/site/role", site_role),
        web.get("/api/site/snapshot", site_snapshot),
        web.post("/api/site/snapshot", site_snapshot),
        web.post("/api/site/replay", site_replay),
        web.get("/api/sessions/all", get_all_sessions),
        web.route("*", "/peer/{host}", peer_proxy),
        web.route("*", "/peer/{host}/{tail:.*}", peer_proxy),
    ]
