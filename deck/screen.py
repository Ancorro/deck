"""The Screen tab: VNC server/bridge, phone screen (Windows/WSL virtual monitor), HTTP/WS routes, and idle shutdown."""
import asyncio
import json
import os
import socket
import subprocess
import time
from pathlib import Path
from typing import Any, cast

import aiohttp
from aiohttp import web

from . import config, store

SCHTASKS = "/mnt/c/Windows/System32/schtasks.exe"
VNC_HOOK_SECONDS = 120  # how long a vnc.json vnc_on/vnc_off command may take (it may start a whole desktop)
POWERSHELL = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
PHONESCREEN = Path(__file__).parent / "win" / "phonescreen.ps1"
VNC_IDLE = 60
PHONE_IDLE = 180


def screen() -> dict[str, Any]:
    """Screen tab config. The VNC server is loopback-only; the bridge is served on this origin at `path`."""
    cfg = store.read_json(Path(config.VNC_FILE), None)
    if not isinstance(cfg, dict):
        return {"enabled": False}
    d = cast(dict[str, Any], cfg)
    return {"enabled": True, "path": d.get("path", "/vnc/websockify"), "password": d.get("password", ""),
            "bridge": bool(d.get("bridge"))}


def vnc_bridge() -> str:
    """websockify's local address from vnc.json, or "" (none: the Screen tab isn't served over iroh)."""
    cfg = store.read_json(Path(config.VNC_FILE), {})
    return str(cast(dict[str, Any], cfg).get("bridge", "")) if isinstance(cfg, dict) else ""


def vnc_service(state: str) -> bool:
    """Start ("on") or stop ("off") the VNC server using vnc.json hook or scheduled task."""
    cfg = store.read_json(Path(config.VNC_FILE), {})
    hook = cast(dict[str, Any], cfg).get(f"vnc_{state}") if isinstance(cfg, dict) else None
    if isinstance(hook, list) and hook and all(isinstance(a, str) for a in cast(list[Any], hook)):
        try:
            subprocess.run([os.path.expanduser(a) for a in cast(list[str], hook)], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=VNC_HOOK_SECONDS, **config.OWN_CONSOLE)
        except (OSError, subprocess.TimeoutExpired):
            return False
        return True
    exe = os.path.join(os.environ.get("SystemRoot", "C:/Windows"), "System32", "schtasks.exe") if config.WINDOWS else SCHTASKS
    if not os.path.exists(exe):
        return False
    r = subprocess.run([exe, "/run", "/tn", f"Deck VNC {state}"], capture_output=True, text=True, timeout=15,
                       encoding="utf-8", errors="replace", **config.OWN_CONSOLE)
    return r.returncode == 0


def vnc_listening(addr: str = "127.0.0.1:5900") -> bool:
    host, _, port = addr.rpartition(":")
    try:
        socket.create_connection((host, int(port)), timeout=0.5).close()
        return True
    except OSError:
        return False


def phone_screen(action: str = "status", w: int = 0, h: int = 0) -> dict[str, Any] | list[Any] | None:
    """Screen tab's phone screen: a portrait virtual monitor on a Windows or WSL host."""
    if config.WINDOWS:
        root = os.environ.get("SystemRoot", "C:/Windows")
        ps, win = os.path.join(root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe"), str(PHONESCREEN)
    else:
        ps = POWERSHELL
        if not os.path.exists(ps):
            return None
        win = subprocess.run(["wslpath", "-w", str(PHONESCREEN)], capture_output=True, text=True,
                             encoding="utf-8", errors="replace").stdout.strip()
    args = [ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", win, action]
    if action in ("on", "move"):
        args += [str(int(w)), str(int(h))]
    r = subprocess.run(args, capture_output=True, text=True, timeout=30, encoding="utf-8", errors="replace",
                       **config.OWN_CONSOLE)
    out = r.stdout.strip().splitlines()
    try:
        return cast(dict[str, Any] | list[Any], json.loads(out[-1]))
    except (IndexError, ValueError):
        if action == "status":
            return None
        said = (r.stderr or r.stdout).strip()
        raise RuntimeError(said.splitlines()[0] if said else "phone screen failed") from None


# ---- HTTP/WS routes and idle shutdown loops ----

async def get_screen(request: web.Request) -> web.Response:
    from .api import access  # noqa: PLC0415
    cfg = screen()
    if cfg["enabled"] and access.via_tunnel(request) and not cfg["bridge"]:
        return web.json_response({"enabled": False, "why": 'Screen over iroh needs "bridge" in vnc.json (docs/screen.md)'})
    return web.json_response(cfg)


async def vnc_up(lock: asyncio.Lock | None = None) -> None:
    async def start() -> None:
        if await asyncio.to_thread(vnc_listening) or not await asyncio.to_thread(vnc_service, "on"):
            return
        for _ in range(40):
            await asyncio.sleep(0.25)
            if await asyncio.to_thread(vnc_listening):
                return

    if lock is not None:
        async with lock:
            await start()
    else:
        await start()


async def pipe_vnc(request: web.Request, bridge: str, lock: asyncio.Lock | None = None) -> web.WebSocketResponse:
    from .api import ws_pipe  # noqa: PLC0415  (api/__init__ imports screen routes)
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
    bridge = vnc_bridge()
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
        if not state["streams"] and time.time() - state["idle"] > VNC_IDLE and vnc_bridge():
            async with lock:
                if not state["streams"] and time.time() - state["idle"] > VNC_IDLE and vnc_bridge():
                    state["idle"] = float("inf")
                    try:
                        await asyncio.to_thread(vnc_service, "off")
                    except (OSError, subprocess.SubprocessError):
                        pass
        await asyncio.sleep(15)


async def phone_screen_route(request: web.Request) -> web.Response:
    if request.method == "GET":
        return web.json_response(await asyncio.to_thread(phone_screen))
    from .api import bad_request, read_json_obj  # noqa: PLC0415
    body = await read_json_obj(request)
    ps = cast(dict[str, Any], request.app["phonestate"])
    if body.get("keep"):
        ps["seen"] = time.time()
        return web.json_response({"ok": True})
    lock = cast(asyncio.Lock, ps.setdefault("lock", asyncio.Lock()))
    try:
        async with lock:
            if body.get("on"):
                res = await asyncio.to_thread(phone_screen, "on", int(body["w"]), int(body["h"]))
                ps["seen"] = time.time()
            else:
                res = await asyncio.to_thread(phone_screen, "off")
                ps["seen"] = None
    except (KeyError, TypeError, ValueError, RuntimeError) as e:
        return bad_request(e)
    return web.json_response(res)


async def phone_idle_loop(app: dict[str, Any] | web.Application) -> None:
    ps = cast(dict[str, Any], app["phonestate"])
    lock = cast(asyncio.Lock, ps.setdefault("lock", asyncio.Lock()))
    try:
        cur = await asyncio.to_thread(phone_screen)
        on = isinstance(cur, dict) and bool(cur.get("on"))
    except (OSError, subprocess.SubprocessError):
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
                        await asyncio.to_thread(phone_screen, "off")
                    except (OSError, subprocess.SubprocessError, RuntimeError):
                        pass


async def phone_windows_route(request: web.Request) -> web.Response:
    if request.method == "GET":
        return web.json_response(await asyncio.to_thread(phone_screen, "windows"))
    from .api import bad_request, read_json_obj  # noqa: PLC0415
    body = await read_json_obj(request)
    try:
        res = await asyncio.to_thread(phone_screen, "move", int(body["hwnd"]), 1 if body.get("phone") else 0)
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
