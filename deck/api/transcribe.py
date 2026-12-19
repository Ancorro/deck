"""Speech-to-text HTTP and live streaming WebSocket proxy with optional on-demand auto-start (DECK_TRANSCRIBE_CMD)."""
import asyncio
import os
import re
import subprocess
import time
import urllib.parse
from typing import Any, cast

import aiohttp
from aiohttp import web

from .. import agents, config, settings
from . import ws_pipe

STT_START_WAIT = 15.0
STT_START_POLL = 0.25
STT_START_COOLDOWN = 10.0


def _transcribe_ws_url() -> str:
    if config.TRANSCRIBE_WS_URL:
        return config.TRANSCRIBE_WS_URL
    u = config.TRANSCRIBE_URL
    if not u:
        return ""
    if u.startswith("http://"):
        u = "ws://" + u[len("http://"):]
    elif u.startswith("https://"):
        u = "wss://" + u[len("https://"):]
    return re.sub(r"/transcribe/?$", "/ws", u)


def _with_stt_model(url: str, model: str = "") -> str:
    picked = (model or str(settings.settings().get("stt_model") or "")).strip()
    if not picked or picked == "auto":
        return url
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}model={urllib.parse.quote(picked, safe='')}"


def _transcribe_health_url() -> str:
    return re.sub(r"/transcribe/?$", "/health", config.TRANSCRIBE_URL) if config.TRANSCRIBE_URL else ""


def _split_transcribe_cmd(cmd: str) -> list[str]:
    return [p for raw in agents.split_command(cmd) if (p := os.path.expanduser(raw))]


def _spawn_transcribe_cmd() -> bool:
    args = _split_transcribe_cmd(config.TRANSCRIBE_CMD)
    if not args:
        return False
    try:
        if config.WINDOWS:
            flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
            subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             close_fds=True, creationflags=flags)
        else:
            subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             close_fds=True, start_new_session=True)
        return True
    except OSError:
        return False


async def _transcribe_ready(app: web.Application) -> bool:
    url = _transcribe_health_url()
    if not url:
        return False
    try:
        async with app["peer_http"].get(url, timeout=aiohttp.ClientTimeout(total=1.5, sock_connect=0.8)) as r:
            return int(r.status) < 500
    except (TimeoutError, OSError, aiohttp.ClientError):
        return False


async def transcribe_up(app: web.Application) -> bool:
    """Start or restart the configured STT service via DECK_TRANSCRIBE_CMD when unreachable."""
    if not config.TRANSCRIBE_CMD or not config.TRANSCRIBE_URL:
        return False
    state = cast(dict[str, Any], app.setdefault("sttstate", {}))
    lock = cast(asyncio.Lock, state.setdefault("lock", asyncio.Lock()))
    async with lock:
        if await _transcribe_ready(app):
            return True
        now = time.monotonic()
        last = state.get("started")
        if last is not None and now - float(last) < STT_START_COOLDOWN:
            return await _transcribe_ready(app)
        state["started"] = now
        if not await asyncio.to_thread(_spawn_transcribe_cmd):
            return False
        deadline = time.monotonic() + STT_START_WAIT
        while time.monotonic() < deadline:
            await asyncio.sleep(STT_START_POLL)
            if await _transcribe_ready(app):
                return True
        return False


async def transcribe_models(request: web.Request) -> web.Response:
    """Query the configured modular STT service for its available models/backends."""
    if not config.TRANSCRIBE_URL:
        return web.json_response({"models": [], "configured": False, "reachable": False})
    url = re.sub(r"/transcribe/?$", "/models", config.TRANSCRIBE_URL)
    for attempt in range(2):
        try:
            async with request.app["peer_http"].get(url, timeout=aiohttp.ClientTimeout(total=5, sock_connect=2)) as r:
                if r.status == 200:
                    return web.json_response({**(await r.json(content_type=None)), "configured": True, "reachable": True})
        except (TimeoutError, OSError, aiohttp.ClientError, ValueError):
            pass
        if attempt == 0 and config.TRANSCRIBE_CMD and await transcribe_up(request.app):
            continue
        break
    return web.json_response({"models": [], "configured": True, "reachable": False})


async def transcribe_ws(request: web.Request) -> web.StreamResponse:
    """Bidirectional WebSocket proxy for live word-by-word STT (16 kHz Int16 PCM in, JSON {text, final} out)."""
    url = _transcribe_ws_url()
    if not url:
        return web.json_response({"error": "no DECK_TRANSCRIBE_URL on this host"}, status=404)
    url = _with_stt_model(url, request.query.get("model", ""))
    ws_timeout = cast(Any, aiohttp).ClientWSTimeout(ws_close=5.0) if hasattr(aiohttp, "ClientWSTimeout") else 5.0
    upstream = None
    for attempt in range(2):
        try:
            upstream = await request.app["peer_http"].ws_connect(url, timeout=ws_timeout, heartbeat=30.0)
            break
        except (TimeoutError, OSError, aiohttp.ClientError) as e:
            if attempt == 0 and config.TRANSCRIBE_CMD and await transcribe_up(request.app):
                continue
            return web.json_response({"error": f"streaming speech-to-text not reachable ({e.__class__.__name__})"}, status=502)
    ws = web.WebSocketResponse(max_msg_size=4 * 1024 * 1024, heartbeat=25)
    await ws.prepare(request)
    return await ws_pipe(ws, upstream)


async def transcribe(request: web.Request) -> web.Response:
    if not config.TRANSCRIBE_URL:
        return web.json_response({"error": "no DECK_TRANSCRIBE_URL on this host"}, status=404)
    audio = await request.read()
    url = _with_stt_model(config.TRANSCRIBE_URL, request.query.get("model", ""))
    for attempt in range(2):
        try:
            async with request.app["peer_http"].post(url, data=audio, headers={"Content-Type": request.content_type},
                                                     timeout=aiohttp.ClientTimeout(total=120, sock_connect=3)) as r:
                if r.status in (502, 503) and attempt == 0 and config.TRANSCRIBE_CMD and await transcribe_up(request.app):
                    continue
                return web.json_response(await r.json(content_type=None), status=r.status)
        except (TimeoutError, OSError, aiohttp.ClientError, ValueError) as e:
            if attempt == 0 and config.TRANSCRIBE_CMD and await transcribe_up(request.app):
                continue
            return web.json_response({"error": f"speech-to-text not reachable ({e.__class__.__name__}): is it running?"},
                                     status=502)
    return web.json_response({"error": "speech-to-text not reachable"}, status=502)


def routes() -> list[web.RouteDef]:
    return [
        web.post("/api/transcribe", transcribe),
        web.get("/api/transcribe/models", transcribe_models),
        web.get("/ws/transcribe", transcribe_ws),
    ]
