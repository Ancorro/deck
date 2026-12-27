"""Routes for the computer's screen, and switching its viewer off when nobody watches."""
import asyncio
import subprocess
import time
from typing import Any, cast

import aiohttp
from aiohttp import web

from ..features import screen
from . import bad_request, identity, read_json_obj, ws_pipe

VNC_IDLE = 60
PHONE_IDLE = 180


async def get_screen(request: web.Request) -> web.Response:
    cfg = screen.screen()
    if cfg["enabled"] and identity.via_tunnel(request) and not cfg["bridge"]:
        return web.json_response({"enabled": False, "why": 'Screen over iroh needs "bridge" in vnc.json'})
    return web.json_response(cfg)


async def vnc_up(lock: asyncio.Lock | None = None) -> None:
    async def start() -> None:
        if await asyncio.to_thread(screen.vnc_listening) or not await asyncio.to_thread(screen.vnc_service, "on"):
            return
        for _ in range(40):
            await asyncio.sleep(0.25)
            if await asyncio.to_thread(screen.vnc_listening):
                return

    if lock is not None:
        async with lock:
            await start()
    else:
        await start()


async def pipe_vnc(request: web.Request, bridge: str, lock: asyncio.Lock | None = None) -> web.WebSocketResponse:
    await vnc_up(lock)
    try:
        up = await request.app["peer_http"].ws_connect(f"ws://{bridge}/{request.match_info['tail']}", protocols=("binary",),
                                                       max_msg_size=0)
    except (TimeoutError, aiohttp.ClientError, OSError):
        raise web.HTTPBadGateway(text="the VNC bridge isn't running") from None
    ws = web.WebSocketResponse(protocols=("binary",), max_msg_size=0)
    await ws.prepare(request)
    return await ws_pipe(ws, up)


async def vnc_bridge_ws(request: web.Request) -> web.WebSocketResponse:
    bridge = screen.vnc_bridge()
    if not bridge or request.headers.get("Upgrade", "").lower() != "websocket":
        raise web.HTTPNotFound()
    vnc = cast(dict[str, Any], request.app["vncstate"])
    lock = cast(asyncio.Lock, vnc.setdefault("lock", asyncio.Lock()))
    vnc["streams"] += 1
    vnc["idle"] = float("inf")
    try:
        return await pipe_vnc(request, bridge, lock)
    finally:
        vnc["streams"] -= 1
        if vnc["streams"] <= 0:
            vnc["idle"] = time.time()


async def vnc_idle_loop(app: dict[str, Any] | web.Application) -> None:
    state = cast(dict[str, Any], app["vncstate"])
    lock = cast(asyncio.Lock, state.setdefault("lock", asyncio.Lock()))
    while True:
        if not state["streams"] and time.time() - state["idle"] > VNC_IDLE and screen.vnc_bridge():
            async with lock:
                if not state["streams"] and time.time() - state["idle"] > VNC_IDLE and screen.vnc_bridge():
                    state["idle"] = float("inf")
                    try:
                        await asyncio.to_thread(screen.vnc_service, "off")
                    except (OSError, subprocess.SubprocessError):
                        pass
        await asyncio.sleep(15)


async def phone_screen_route(request: web.Request) -> web.Response:
    if request.method == "GET":
        return web.json_response(await asyncio.to_thread(screen.phone_screen))
    body = await read_json_obj(request)
    ps = cast(dict[str, Any], request.app["phonestate"])
    if body.get("keep"):
        ps["seen"] = time.time()
        return web.json_response({"ok": True})
    lock = cast(asyncio.Lock, ps.setdefault("lock", asyncio.Lock()))
    try:
        async with lock:
            if body.get("on"):
                res = await asyncio.to_thread(screen.phone_screen, "on", int(body["w"]), int(body["h"]))
                ps["seen"] = time.time()
            else:
                res = await asyncio.to_thread(screen.phone_screen, "off")
                ps["seen"] = None
    except (KeyError, TypeError, ValueError, RuntimeError) as e:
        return bad_request(e)
    return web.json_response(res)


async def phone_idle_loop(app: dict[str, Any] | web.Application) -> None:
    ps = cast(dict[str, Any], app["phonestate"])
    lock = cast(asyncio.Lock, ps.setdefault("lock", asyncio.Lock()))
    try:
        cur = await asyncio.to_thread(screen.phone_screen)
        on = isinstance(cur, dict) and bool(cur.get("on"))
    except (OSError, subprocess.SubprocessError, RuntimeError):
        on = False
    ps["seen"] = time.time() if on else None
    while True:
        await asyncio.sleep(30)
        seen = ps["seen"]
        if seen is not None and time.time() - seen > PHONE_IDLE:
            async with lock:
                seen = ps["seen"]
                if seen is not None and time.time() - seen > PHONE_IDLE:
                    ps["seen"] = None
                    try:
                        await asyncio.to_thread(screen.phone_screen, "off")
                    except (OSError, subprocess.SubprocessError, RuntimeError):
                        pass


async def phone_windows_route(request: web.Request) -> web.Response:
    if request.method == "GET":
        return web.json_response(await asyncio.to_thread(screen.phone_screen, "windows"))
    body = await read_json_obj(request)
    try:
        res = await asyncio.to_thread(screen.phone_screen, "move", int(body["hwnd"]), 1 if body.get("phone") else 0)
    except (KeyError, TypeError, ValueError, RuntimeError) as e:
        return bad_request(e)
    return web.json_response(res)


def routes() -> list[web.RouteDef]:
    return [
        web.get("/api/screen", get_screen),
        web.get("/vnc/{tail:.*}", vnc_bridge_ws),
        web.get("/api/screen/phone", phone_screen_route),
        web.post("/api/screen/phone", phone_screen_route),
        web.get("/api/screen/windows", phone_windows_route),
        web.post("/api/screen/windows", phone_windows_route),
    ]
