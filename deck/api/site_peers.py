import asyncio
import posixpath
import re
import tarfile
import time
import urllib.parse
from typing import Any, cast

import aiohttp
from aiohttp import web

from .. import auth, config, settings, site
from . import access, host, host_only, sessions, ws_close_timeout, ws_pipe

PEER_WANTED = 20
PEER_POLL = 5
PEER_FRESH = 15
PEER_MISSES = 3
_PEER_INTERNAL = re.compile(r"^api/(site/(role|snapshot|replay)|move-in|sessions/peer|logins/apply)(/|$)")


async def all_sessions(app: web.Application, local_list: list[dict[str, Any]]) -> dict[str, Any]:
    hosts_list = cast(list[dict[str, Any]], (await asyncio.to_thread(settings.hosts))["hosts"])
    seen = cast(dict[str, dict[str, Any]], app["peerstate"]["seen"])
    out: list[dict[str, Any]] = [
        {"name": h["name"], "online": True, "sessions": local_list} if h["current"]
        else {"name": h["name"], **seen.get(h["name"], {"online": None, "sessions": []})}
        for h in hosts_list
    ]
    for name in site.nodes(hosts_list):
        if not any(h["name"] == name for h in out) and name != config.HOST_NAME:
            out.append({"name": name, "online": False, "sessions": seen.get(name, {}).get("sessions", [])})
    if not any(h["name"] == config.HOST_NAME for h in out):
        out.insert(0, {"name": config.HOST_NAME, "online": True, "sessions": local_list})
    site_st = await asyncio.to_thread(site.status, hosts_list)
    return {"current": config.HOST_NAME, "hosts": out, "sync": {"rev": site.rev(), "role": site.role()},
            "site": site_st}


async def get_all_sessions(request: web.Request) -> web.Response:
    request.app["peerstate"]["wanted"] = time.time()
    return web.json_response(await all_sessions(request.app, sessions.local(request.app)))


async def refresh_peer(app: web.Application, h: dict[str, Any]) -> None:
    name = str(h["name"])
    seen = cast(dict[str, dict[str, Any]], app["peerstate"]["seen"])
    try:
        async with app["peer_http"].get(settings.peer_url(h, "/api/sessions"), timeout=aiohttp.ClientTimeout(total=4),
                                        headers=auth.host_headers()) as r:
            if r.status == 200:
                got = await r.json()
                old = seen.get(name, {})
                if old.get("sessions") != got or old.get("online") is not True:
                    sessions.notify(app)
                seen[name] = {"online": True, "sessions": got, "misses": 0}
                return
    except (TimeoutError, aiohttp.ClientError, OSError, ValueError):
        pass
    old = seen.get(name, {})
    misses = int(old.get("misses", 0)) + 1
    if misses == PEER_MISSES:
        sessions.notify(app)
    seen[name] = {"online": False if misses >= PEER_MISSES else old.get("online"),
                  "sessions": old.get("sessions", []), "misses": misses}


async def peers_loop(app: web.Application) -> None:
    while True:
        try:
            if time.time() - app["peerstate"]["wanted"] < PEER_WANTED and auth.host_key():
                now = time.time()
                pushed = cast(dict[str, float], app["peerstate"]["pushed"])
                peers = await asyncio.to_thread(settings.peers)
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


async def peer_proxy(request: web.Request) -> web.StreamResponse:
    peers = await asyncio.to_thread(settings.peers)
    peer, tail = _resolve_peer_target(request, peers)
    base = settings.peer_url(peer, "")
    headers = {**auth.host_headers(), "X-Deck-Device": await access.asender(request), "X-Deck-Proxy": "1"}
    if request.headers.get("Upgrade", "").lower() == "websocket":
        return await _proxy_ws(request, base, tail, headers)
    if request.content_type and request.can_read_body:
        headers["Content-Type"] = request.headers["Content-Type"]
    fast_get = request.method == "GET" and tail in (
        "api/settings", "api/sessions", "api/hosts", "api/transcribe/models", "api/flowspec/workflows",
    )
    req_timeout = (aiohttp.ClientTimeout(total=12, sock_connect=4) if fast_get
                   else aiohttp.ClientTimeout(total=150, sock_connect=5))
    try:
        async with request.app["peer_http"].request(
            request.method, f"{base}/{tail}", params=request.query, data=await request.read() or None,
            headers=headers, timeout=req_timeout,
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
        task = asyncio.get_running_loop().create_task(refresh_peer(request.app, peer))
        if (bg := request.app.get("bg_tasks")) is not None:
            bg.add(task)
            task.add_done_callback(bg.discard)
    return web.Response(status=status, body=body,
                        headers={"Content-Type": ctype, "X-Deck-Assets": host.assets_version(), **extra_headers})


async def site_role(request: web.Request) -> web.Response:
    host_only(request)
    return web.json_response(await asyncio.to_thread(site.status))


async def site_info(_request: web.Request) -> web.Response:
    def _build() -> dict[str, Any]:
        hosts_list = settings.hosts()["hosts"]
        w = site.writer(hosts_list) or {}
        return {**site.status(hosts_list), "writer_url": w.get("web") or w.get("url", ""), "me": config.HOST_NAME}
    return web.json_response(await asyncio.to_thread(_build))


async def site_snapshot(request: web.Request) -> web.Response:
    host_only(request)
    if request.method == "POST":
        if site.role() == "writer":
            return web.json_response({"error": "this node is the writer", "rev": site.rev()}, status=409)
        try:
            r = await asyncio.to_thread(site.restore, await request.read())
        except (ValueError, tarfile.TarError) as e:
            return web.json_response({"error": str(e)}, status=400)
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
        web.get("/api/site/snapshot", site_snapshot),
        web.post("/api/site/snapshot", site_snapshot),
        web.post("/api/site/replay", site_replay),
        web.get("/api/sessions/all", get_all_sessions),
        web.route("*", "/peer/{host}", peer_proxy),
        web.route("*", "/peer/{host}/{tail:.*}", peer_proxy),
    ]
