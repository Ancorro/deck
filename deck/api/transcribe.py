import asyncio
import os
import re
import subprocess
import time
import urllib.parse
from pathlib import Path
from typing import Any, cast

import aiohttp
from aiohttp import web

from ..agents import agent_programs
from ..core import config, settings
from . import ws_close_timeout, ws_pipe

STT_START_WAIT = 15.0
STT_START_POLL = 0.25
STT_START_COOLDOWN = 10.0
_STT_MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,119}")


def _sibling_url(url: str, endpoint: str) -> str:
    """The speech server's other endpoint next to .../transcribe."""
    return re.sub(r"/transcribe/?$", f"/{endpoint}", url)


def _transcribe_ws_url() -> str:
    return config.TRANSCRIBE_WS_URL or _sibling_url(re.sub(r"^http(?=s?://)", "ws", config.TRANSCRIBE_URL), "ws")


def _with_stt_model(url: str, model: str = "") -> str:
    picked = (model or settings.scalar("stt_model")).strip()
    if not picked or picked == "auto":
        return url
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}model={urllib.parse.quote(picked, safe='')}"


def _split_transcribe_cmd(cmd: str) -> list[str]:
    return [p for raw in agent_programs.split_command(cmd) if (p := os.path.expanduser(raw))]


def _spawn_transcribe_cmd() -> bool:
    args = _split_transcribe_cmd(config.TRANSCRIBE_CMD)
    if not args:
        return False
    detach: dict[str, Any] = {"start_new_session": True}
    if config.WINDOWS:
        detach = {"creationflags": config.DETACHED}
    try:
        subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         close_fds=True, **detach)
        return True
    except OSError:
        return False


async def _transcribe_ready(app: web.Application) -> bool:
    url = _sibling_url(config.TRANSCRIBE_URL, "health")
    if not url:
        return False
    try:
        async with app["peer_http"].get(url, timeout=aiohttp.ClientTimeout(total=1.5, sock_connect=0.8)) as r:
            return int(r.status) < 500
    except (TimeoutError, OSError, aiohttp.ClientError):
        return False


async def transcribe_up(app: web.Application) -> bool:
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
    if not config.TRANSCRIBE_URL:
        return web.json_response({"models": [], "configured": False, "reachable": False})
    url = _sibling_url(config.TRANSCRIBE_URL, "models")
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
    url = _transcribe_ws_url()
    if not url:
        return web.json_response({"error": "no DECK_TRANSCRIBE_URL on this host"}, status=404)
    url = _with_stt_model(url, request.query.get("model", ""))
    upstream = None
    for attempt in range(2):
        try:
            upstream = await request.app["peer_http"].ws_connect(url, timeout=ws_close_timeout(5.0), heartbeat=30.0)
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


STT_MODEL_FILES = ("encoder.int8.onnx", "decoder.onnx", "joiner.onnx", "tokens.txt")
STT_MODEL_REPO = os.environ.get("DECK_STT_MODEL_REPO", "Ancorro/parakeet-unified-en-0.6b-mixed-onnx")


def _stt_model_dir() -> Path:
    custom = os.environ.get("DECK_STT_MODEL_DIR", "").strip()
    if custom:
        return Path(os.path.expanduser(custom))
    return Path.home() / ".cache" / "deck-stt" / "parakeet-unified-en-0.6b-mixed-onnx"


def _hf_token() -> str:
    tok = os.environ.get("HF_TOKEN") or os.environ.get("HUGGING_FACE_HUB_TOKEN") or ""
    if tok.strip():
        return tok.strip()
    p = Path.home() / ".cache" / "huggingface" / "token"
    try:
        return p.read_text(encoding="utf-8").strip() if p.is_file() else ""
    except OSError:
        return ""


async def transcribe_model_file(request: web.Request) -> web.StreamResponse:
    name = request.match_info.get("name", "")
    if name not in STT_MODEL_FILES:
        return web.json_response({"error": "unknown model file"}, status=404)
    model_dir = _stt_model_dir()
    dst = model_dir / name
    if not (dst.is_file() and dst.stat().st_size > 0):
        locks = cast(dict[str, asyncio.Lock], request.app.setdefault("stt_dl_locks", {}))
        lock = locks.setdefault(name, asyncio.Lock())
        async with lock:
            if not (dst.is_file() and dst.stat().st_size > 0):
                model_dir.mkdir(parents=True, exist_ok=True)
                part = model_dir / f"{name}.part"
                url = f"https://huggingface.co/{STT_MODEL_REPO}/resolve/main/{name}"
                headers: dict[str, str] = {}
                if tok := await asyncio.to_thread(_hf_token):
                    headers["Authorization"] = f"Bearer {tok}"
                try:
                    async with request.app["peer_http"].get(
                        url, headers=headers, timeout=aiohttp.ClientTimeout(total=600, sock_connect=15)
                    ) as r:
                        if r.status != 200:
                            return web.json_response({"error": f"upstream HTTP {r.status} for {name}"}, status=502)
                        with part.open("wb") as fh:
                            async for chunk in r.content.iter_chunked(256 * 1024):
                                await asyncio.to_thread(fh.write, chunk)
                    await asyncio.to_thread(part.replace, dst)
                except (TimeoutError, OSError, aiohttp.ClientError) as e:
                    part.unlink(missing_ok=True)
                    return web.json_response({"error": f"model fetch failed: {e.__class__.__name__}"}, status=502)
                except BaseException:
                    part.unlink(missing_ok=True)
                    raise
    return web.FileResponse(dst)


def routes() -> list[web.RouteDef]:
    return [
        web.post("/api/transcribe", transcribe),
        web.get("/api/transcribe/models", transcribe_models),
        web.get("/api/transcribe/model-file/{name}", transcribe_model_file),
        web.get("/ws/transcribe", transcribe_ws),
    ]


def _stt_model(_c: dict[str, Any], v: Any) -> str:
    val = str(v or "auto").strip()[:120]
    if val and not _STT_MODEL_RE.fullmatch(val):
        raise ValueError("invalid stt_model")
    return val or "auto"


settings.register(stt_model=_stt_model)
