"""All-hosts sessions list, peer polling loop, and /peer proxy."""
import asyncio
import posixpath
import re
import time
import urllib.parse
from typing import Any, cast

import aiohttp
from aiohttp import web

from .. import auth, config, settings, site
from . import access, host, sessions, ws_pipe

PEER_WANTED = 20
PEER_POLL = 5
PEER_FRESH = 15
PEER_MISSES = 3
_PEER_INTERNAL = re.compile(r"^api/(site/(role|snapshot|replay)|move-in|sessions/peer)(/|$)")


async def all_sessions(app: web.Application, local_list: list[dict[str, Any]]) -> dict[str, Any]:
    seen = cast(dict[str, dict[str, Any]], app["peerstate"]["seen"])
    out: list[dict[str, Any]] = [
        {"name": h["name"], "online": True, "sessions": local_list} if h["current"]
        else {"name": h["name"], **seen.get(h["name"], {"online": None, "sessions": []})}
        for h in settings.hosts()["hosts"]
    ]
    for name in site.nodes():
        if not any(h["name"] == name for h in out) and name != config.HOST_NAME:
            out.append({"name": name, "online": False, "sessions": seen.get(name, {}).get("sessions", [])})
    if not any(h["name"] == config.HOST_NAME for h in out):
        out.insert(0, {"name": config.HOST_NAME, "online": True, "sessions": local_list})
    return {"current": config.HOST_NAME, "hosts": out, "sync": {"rev": site.rev(), "role": site.role()},
            "site": site.status()}


async def get_all_sessions(request: web.Request) -> web.Response:
    request.app["peerstate"]["wanted"] = time.time()
    return web.json_response(await all_sessions(request.app, sessions.local(request.app)))


def _notify_live(app: web.Application) -> None:
    app["peerstate"]["changed"] = time.time()
    if "livestate" in app and "notify" in app["livestate"]:
        app["livestate"]["notify"].set()


async def refresh_peer(app: web.Application, h: dict[str, Any]) -> None:
    name = str(h["name"])
    seen = cast(dict[str, dict[str, Any]], app["peerstate"]["seen"])
    try:
        async with app["peer_http"].get(str(h["url"]).rstrip("/") + "/api/sessions",
                                        timeout=aiohttp.ClientTimeout(total=4),
                                        headers={"Authorization": f"Bearer {auth.host_key()}"}) as r:
            if r.status == 200:
                got = await r.json()
                old = seen.get(name, {})
                if old.get("sessions") != got or old.get("online") is not True:
                    _notify_live(app)
                seen[name] = {"online": True, "sessions": got, "misses": 0}
                return
    except (TimeoutError, aiohttp.ClientError, OSError, ValueError):
        pass
    old = seen.get(name, {})
    misses = int(old.get("misses", 0)) + 1
    if misses == PEER_MISSES:
        _notify_live(app)
    seen[name] = {"online": False if misses >= PEER_MISSES else old.get("online"),
                  "sessions": old.get("sessions", []), "misses": misses}


async def peers_loop(app: web.Application) -> None:
    while True:
        if time.time() - app["peerstate"]["wanted"] < PEER_WANTED and auth.host_key():
            now = time.time()
            pushed = cast(dict[str, float], app["peerstate"].get("pushed") or {})
            stale = [h for h in settings.hosts()["hosts"] if not h["current"] and now - pushed.get(h["name"], 0) >= PEER_FRESH]
            if stale:
                await asyncio.gather(*(refresh_peer(app, h) for h in stale))
        await asyncio.sleep(PEER_POLL)


def _resolve_peer_target(request: web.Request) -> tuple[dict[str, Any], str]:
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
    return peer, tail


async def _proxy_ws(request: web.Request, base: str, tail: str, headers: dict[str, str]) -> web.WebSocketResponse:
    url = re.sub(r"^http", "ws", base) + "/" + tail
    protos = tuple(p.strip() for p in request.headers.get("Sec-WebSocket-Protocol", "").split(",") if p.strip())
    ws_timeout = cast(Any, aiohttp).ClientWSTimeout(ws_close=5) if hasattr(aiohttp, "ClientWSTimeout") else 5
    try:
        up = await request.app["peer_http"].ws_connect(
            url, params=request.query, headers=headers, heartbeat=25, max_msg_size=0,
            timeout=ws_timeout, **({"protocols": protos} if protos else {}),
        )
    except (TimeoutError, aiohttp.ClientError, OSError):
        raise web.HTTPBadGateway(text=f"{request.match_info['host']} is offline") from None
    ws = web.WebSocketResponse(heartbeat=25, max_msg_size=0, protocols=(up.protocol,) if up.protocol else ())
    await ws.prepare(request)
    return await ws_pipe(ws, up)


async def peer_proxy(request: web.Request) -> web.StreamResponse:
    peer, tail = _resolve_peer_target(request)
    base, key = str(peer["url"]).rstrip("/"), auth.host_key()
    headers = {"Authorization": f"Bearer {key}", "X-Deck-Device": await access.asender(request), "X-Deck-Proxy": "1"}
    if request.headers.get("Upgrade", "").lower() == "websocket":
        return await _proxy_ws(request, base, tail, headers)
    if request.content_type and request.can_read_body:
        headers["Content-Type"] = request.headers["Content-Type"]
    try:
        async with request.app["peer_http"].request(
            request.method, f"{base}/{tail}", params=request.query, data=await request.read() or None,
            headers=headers, timeout=aiohttp.ClientTimeout(total=150, sock_connect=5),
        ) as r:
            body, ctype, status = await r.read(), r.headers.get("Content-Type", "application/json"), r.status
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


def routes() -> list[web.RouteDef]:
    return [
        web.get("/api/sessions/all", get_all_sessions),
        web.route("*", "/peer/{host}", peer_proxy),
        web.route("*", "/peer/{host}/{tail:.*}", peer_proxy),
    ]
