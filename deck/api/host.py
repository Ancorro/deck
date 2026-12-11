"""Host settings, models, logins, updates, static UI pages, APK links, and VNC/phone Screen endpoints."""
import asyncio
import hashlib
import json
import os
import re
import secrets
import shlex
import signal
import subprocess
import time
import urllib.parse
from html import escape as html_escape
from pathlib import Path

from aiohttp import web

from .. import agents, auth, chrome_pane, chrome_window, config, logins, screen, sessions, settings, site, store
from . import access, bad_request, read_json_obj, ws_pipe

STATIC = Path(__file__).resolve().parent.parent / "static"
APP_PARTS = STATIC / "app"
_ASSETS_CACHE: dict = {"at": 0.0, "v": ""}


def assets_version() -> str:
    now = time.time()
    key = str(STATIC)
    if now - _ASSETS_CACHE["at"] < 2.0 and _ASSETS_CACHE.get("key") == key and _ASSETS_CACHE["v"]:
        return _ASSETS_CACHE["v"]
    files = [f for d in (STATIC, APP_PARTS) if d.is_dir() for f in d.iterdir() if f.is_file()]
    v = str(max((int(f.stat().st_mtime) for f in files), default=0))
    _ASSETS_CACHE.update(at=now, v=v, key=key)
    return v


_INDEX_CACHE: dict = {"key": None, "text": ""}


def _read_index() -> str:
    p = STATIC / "index.html"
    try:
        st = p.stat()
        sig = (str(p), st.st_mtime_ns, st.st_size)
    except OSError:
        sig = (str(p), -1, -1)
    if _INDEX_CACHE["key"] == sig and _INDEX_CACHE["text"]:
        return _INDEX_CACHE["text"]
    text = p.read_text(encoding="utf-8")
    _INDEX_CACHE.update(key=sig, text=text)
    return text


async def index(_):
    v = assets_version()
    hname = html_escape(config.HOST_NAME)
    metas = f'<meta charset="utf-8">\n<meta name="deck-assets" content="{v}">\n<meta name="deck-host" content="{hname}">'
    html = (await asyncio.to_thread(_read_index)).replace('<meta charset="utf-8">', metas, 1)
    for name in ("style.css", "app/14-start.js", "screen.js", "icon.svg", "manifest.webmanifest"):
        html = html.replace(f'"/static/{name}"', f'"/static/{name}?v={v}"')
    return web.Response(text=html, content_type="text/html")


async def service_worker(_):
    return web.FileResponse(STATIC / "sw.js", headers={"Cache-Control": "no-cache", "Content-Type": "text/javascript"})


APP_LINK_TTL = 600
_app_links: dict[str, float] = {}


def app_link_ok(token: str) -> bool:
    now = time.time()
    for h, exp in list(_app_links.items()):
        if exp < now:
            _app_links.pop(h, None)
    return bool(token) and hashlib.sha256(token.encode()).hexdigest() in _app_links


async def app_link(request):
    if not (STATIC / "deck.apk").exists():
        msg = "no app build on this host (app/build.sh, or a release's APK at deck/static/deck.apk)"
        return web.json_response({"error": msg}, status=404)
    now = time.time()
    for h, exp in list(_app_links.items()):
        if exp < now:
            _app_links.pop(h, None)
    while len(_app_links) >= 256:
        _app_links.pop(next(iter(_app_links)))
    token = secrets.token_urlsafe(24)
    _app_links[hashlib.sha256(token.encode()).hexdigest()] = now + APP_LINK_TTL
    scheme = request.headers.get("X-Forwarded-Proto") or request.scheme
    return web.json_response({"url": f"{scheme}://{request.host}/static/deck.apk?t={token}", "expires": APP_LINK_TTL})


_RUNNING_COMMIT: str | None = None


def git_head() -> str:
    try:
        r = subprocess.run(["git", "-C", str(config.REPO), "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=5, **config.OWN_CONSOLE)
        return r.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def running_commit() -> str:
    global _RUNNING_COMMIT
    if _RUNNING_COMMIT is None:
        _RUNNING_COMMIT = git_head()
    return _RUNNING_COMMIT


def _settings_payload() -> dict:
    s = settings.settings()
    return {**s, "fresh": not settings.settings_path().exists(),
            "agents": agents.agents_installed(), "agent_specs": agents.client_specs(),
            "notesname": config.NOTES.name, "transcribe": bool(config.TRANSCRIBE_URL),
            "computer": bool(agents.computer_config())}


async def get_settings(_):
    return web.json_response(await asyncio.to_thread(_settings_payload))


async def put_settings(request):
    body = await read_json_obj(request)
    try:
        saved = await asyncio.to_thread(settings.save_settings, body)
    except ValueError as e:
        return bad_request(e)
    return web.json_response(saved)


MODEL_LISTS = {"opencode": ["models"], "pi": ["--list-models"], "agy": ["models"]}


def cli_models(kind: str) -> list[dict] | None:
    from ..bridge import util
    if kind == "claude":
        return [{"model": m, "displayName": m.capitalize()} for m in settings.MODELS["claude"]]
    try:
        out = subprocess.run([*util.resolve(kind), *MODEL_LISTS[kind]], capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=30, stdin=subprocess.DEVNULL,
                             **config.OWN_CONSOLE).stdout
    except (OSError, SystemExit, subprocess.SubprocessError):
        return None
    models = []
    for line in out.splitlines():
        cols = line.split("\t") if kind == "agy" else line.split()
        if kind == "pi":
            if len(cols) < 2 or cols[0] == "provider":
                continue
            cols = [f"{cols[0]}/{cols[1]}"]
        if cols and settings.valid_model(kind, cols[0].strip()):
            mid = cols[0].strip()
            if kind in ("opencode", "pi") and "/" not in mid:
                continue
            models.append({"model": mid, "displayName": (cols[1].strip() if len(cols) > 1 else mid)})
    return models or None


async def _local_models(kind: str) -> list[dict] | None:
    if kind == "codex":
        from ..bridge.codex import live_models
        data = ((await asyncio.to_thread(live_models, [])) or {}).get("data") or []
        return [m for m in data if isinstance(m, dict) and not m.get("hidden")] or None
    if kind != "claude" and kind not in MODEL_LISTS:
        return None
    return await asyncio.to_thread(cli_models, kind)


_models_cache: dict[str, tuple[float, list[dict], str]] = {}
_models_empty_at: dict[str, float] = {}
_models_inflight: dict[str, asyncio.Task] = {}
_models_disk_loaded: Path | None = None
MODELS_TTL = 1800.0
MODELS_EMPTY_TTL = 300.0


def _models_cache_path() -> Path:
    return config.DATA / "models_cache.json"


def _load_models_disk() -> None:
    global _models_disk_loaded
    path = _models_cache_path()
    if _models_disk_loaded == path:
        return
    _models_disk_loaded = path
    if not path.is_file():
        return
    try:
        raw = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return
    if not isinstance(raw, dict):
        return
    for kind, entry in raw.items():
        if kind in _models_cache or not isinstance(entry, dict):
            continue
        ts = entry.get("at")
        data = entry.get("data")
        host = entry.get("host") or config.HOST_NAME
        if isinstance(ts, (int, float)) and isinstance(data, list) and data:
            _models_cache[kind] = (float(ts), data, str(host))


def _models_cache_snapshot() -> dict:
    return {
        kind: {"at": ts, "data": data, "host": host}
        for kind, (ts, data, host) in list(_models_cache.items())
        if data
    }


def _save_models_disk(payload: dict) -> None:
    path = _models_cache_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        store.write_json(path, payload, indent=None, trailing_newline=False)
    except OSError:
        pass


def _refresh_local_models(kind: str) -> asyncio.Task:
    task = _models_inflight.get(kind)
    if task and not task.done():
        return task

    async def _run() -> list[dict]:
        try:
            data = await _local_models(kind) or []
            now = time.time()
            if data:
                _models_cache[kind] = (now, data, config.HOST_NAME)
                _models_empty_at.pop(kind, None)
                await asyncio.to_thread(_save_models_disk, _models_cache_snapshot())
            else:
                _models_empty_at[kind] = now
            return data
        finally:
            if _models_inflight.get(kind) is task:
                _models_inflight.pop(kind, None)

    task = asyncio.create_task(_run())
    _models_inflight[kind] = task
    return task


async def all_models(request):
    _load_models_disk()
    installed = await asyncio.to_thread(agents.agents_installed)
    fresh = request.query.get("fresh") == "1"
    now = time.time()

    async def load_one(kind: str) -> dict:
        spec = agents.SPECS_BY_ID.get(kind) or {}
        hit = _models_cache.get(kind)
        if not fresh and hit:
            data = hit[1]
            if now - hit[0] >= MODELS_TTL:
                _refresh_local_models(kind)
        elif not fresh and (now - _models_empty_at.get(kind, 0.0) < MODELS_EMPTY_TTL):
            data = []
        else:
            data = await _refresh_local_models(kind)
        return {
            "id": kind,
            "name": spec.get("name", kind),
            "glyph": spec.get("glyph", "◈"),
            "models": data,
        }

    providers = await asyncio.gather(*(load_one(k) for k in installed))
    return web.json_response({"providers": list(providers)})


async def agent_models(request):
    import aiohttp
    kind = request.match_info["kind"]
    if kind not in agents.AGENTS:
        return bad_request(f"unknown agent: {kind}")
    if request.query.get("here") == "1" or not auth.host_key():
        result = await _local_models(kind)
        if result is None:
            return web.json_response({"error": f"Could not load {kind} models on this host"}, status=503)
        return web.json_response({"data": result})
    _load_models_disk()
    hit = _models_cache.get(kind)
    if hit and time.time() - hit[0] < MODELS_TTL:
        return web.json_response({"data": hit[1], "host": hit[2]})

    async def ask(name):
        h = site.host_of(name)
        if not h:
            return None
        if h.get("current"):
            return await _local_models(kind)
        try:
            async with request.app["peer_http"].get(f"{h['url'].rstrip('/')}/api/models/{kind}?here=1",
                                                    headers={"Authorization": f"Bearer {auth.host_key()}"},
                                                    timeout=aiohttp.ClientTimeout(total=40, sock_connect=3)) as r:
                return (await r.json()).get("data") or None if r.status == 200 else None
        except (TimeoutError, aiohttp.ClientError, OSError, ValueError):
            return None

    names = site.order()
    got = [(len(r), -i, name, r) for i, (name, r) in enumerate(zip(names, await asyncio.gather(*map(ask, names)))) if r]
    if got:
        _, _, name, result = max(got, key=lambda g: g[:2])
        _models_cache[kind] = (time.time(), result, name)
        await asyncio.to_thread(_save_models_disk, _models_cache_snapshot())
        return web.json_response({"data": result, "host": name})
    return web.json_response({"error": f"Could not load {kind} models on any host"}, status=503)


async def get_logins(request):
    import aiohttp
    fresh = request.query.get("fresh") == "1"
    if request.query.get("here") == "1" or not auth.host_key():
        return web.json_response(await asyncio.to_thread(logins.status, fresh))

    async def ask(name: str):
        h = site.host_of(name)
        if (h and h.get("current")) or (not h and name == config.HOST_NAME):
            return name, await asyncio.to_thread(logins.status, fresh)
        if not h or not h.get("url"):
            return name, None
        q = "?here=1&fresh=1" if fresh else "?here=1"
        try:
            async with request.app["peer_http"].get(
                f"{h['url'].rstrip('/')}/api/logins{q}",
                headers={"Authorization": f"Bearer {auth.host_key()}"},
                timeout=aiohttp.ClientTimeout(total=50, sock_connect=3),
            ) as r:
                data = await r.json() if r.status == 200 else None
                return name, data if isinstance(data, list) else None
        except (TimeoutError, aiohttp.ClientError, OSError, ValueError):
            return name, None

    names = site.order() or [config.HOST_NAME]
    got = [(name, items) for name, items in await asyncio.gather(*map(ask, names)) if items]
    return web.json_response(logins.merge(got))


async def start_login(request):
    try:
        key = await asyncio.to_thread(logins.login_key, request.match_info["tool"],
                                    request.query.get("switch") == "1")
        return web.json_response({"session": await asyncio.to_thread(sessions.start_run, key)})
    except ValueError as e:
        return bad_request(e)


async def get_chrome(request):
    """The Deck Chrome window's sign-in state (deck/chrome_window.py), for Settings → General → Logins on this PC only."""
    if not access.is_local(request):
        raise web.HTTPForbidden()
    return web.json_response(await asyncio.to_thread(chrome_window.status))


async def chrome_signin(request):
    if not access.is_local(request):
        raise web.HTTPForbidden()
    try:
        await asyncio.to_thread(chrome_window.open_signin)
    except ValueError as e:
        return bad_request(e)
    return web.json_response({"ok": True})


async def chrome_pane_cmd(request):
    """Control the embedded Chrome Web pane inside the Deck Chrome app window (Windows, this PC only)."""
    if not access.is_local(request):
        raise web.HTTPForbidden()
    body = await read_json_obj(request)
    try:
        return web.json_response(await chrome_pane.handle(body))
    except ValueError as e:
        return bad_request(e)


async def get_hosts(_):
    return web.json_response(settings.hosts())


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
    picked = (model or settings.settings().get("stt_model") or "").strip()
    if not picked or picked == "auto":
        return url
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}model={urllib.parse.quote(picked, safe='')}"


def _transcribe_health_url() -> str:
    return re.sub(r"/transcribe/?$", "/health", config.TRANSCRIBE_URL) if config.TRANSCRIBE_URL else ""


def _split_transcribe_cmd(cmd: str) -> list[str]:
    if not cmd:
        return []
    try:
        parts = shlex.split(cmd, posix=not config.WINDOWS)
    except ValueError:
        return []
    out = []
    for p in parts:
        if config.WINDOWS and len(p) >= 2 and p[0] == p[-1] and p[0] in ('"', "'"):
            p = p[1:-1]
        p = os.path.expanduser(p)
        if p:
            out.append(p)
    return out


def _spawn_transcribe_cmd() -> bool:
    args = _split_transcribe_cmd(config.TRANSCRIBE_CMD)
    if not args:
        return False
    kw: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "close_fds": True}
    if config.WINDOWS:
        kw["creationflags"] = (subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
                               | subprocess.CREATE_NO_WINDOW)
    else:
        kw["start_new_session"] = True
    try:
        subprocess.Popen(args, **kw)
        return True
    except OSError:
        return False


async def _transcribe_ready(app) -> bool:
    url = _transcribe_health_url()
    if not url:
        return False
    import aiohttp
    try:
        async with app["peer_http"].get(url, timeout=aiohttp.ClientTimeout(total=1.5, sock_connect=0.8)) as r:
            return r.status < 500
    except (TimeoutError, OSError, aiohttp.ClientError):
        return False


STT_START_WAIT = 15.0
STT_START_POLL = 0.25
STT_START_COOLDOWN = 10.0


async def transcribe_up(app) -> bool:
    """Start or restart the configured STT service via DECK_TRANSCRIBE_CMD when unreachable."""
    if not config.TRANSCRIBE_CMD or not config.TRANSCRIBE_URL:
        return False
    state = app.setdefault("sttstate", {})
    lock = state.setdefault("lock", asyncio.Lock())
    async with lock:
        if await _transcribe_ready(app):
            return True
        now = time.monotonic()
        if now - state.get("started", 0.0) < STT_START_COOLDOWN:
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


async def transcribe_models(request):
    """Query the configured modular STT service for its available models/backends."""
    if not config.TRANSCRIBE_URL:
        return web.json_response({"models": [], "configured": False, "reachable": False})
    import aiohttp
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


async def transcribe_ws(request):
    """Bidirectional WebSocket proxy for live word-by-word STT (16 kHz Int16 PCM in, JSON {text, final} out)."""
    url = _transcribe_ws_url()
    if not url:
        return web.json_response({"error": "no DECK_TRANSCRIBE_URL on this host"}, status=404)
    url = _with_stt_model(url, request.query.get("model", ""))
    import aiohttp
    ws_timeout = aiohttp.ClientWSTimeout(ws_close=5.0) if hasattr(aiohttp, "ClientWSTimeout") else 5.0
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


async def transcribe(request):
    if not config.TRANSCRIBE_URL:
        return web.json_response({"error": "no DECK_TRANSCRIBE_URL on this host"}, status=404)
    import aiohttp
    audio = await request.read()
    url = _with_stt_model(config.TRANSCRIBE_URL, request.query.get("model", ""))
    for attempt in range(2):
        try:
            async with request.app["peer_http"].post(url, data=audio,
                                                     headers={"Content-Type": request.content_type},
                                                     timeout=aiohttp.ClientTimeout(total=120, sock_connect=3)) as r:
                if r.status in (502, 503) and attempt == 0 and config.TRANSCRIBE_CMD and await transcribe_up(request.app):
                    continue
                return web.json_response(await r.json(content_type=None), status=r.status)
        except (TimeoutError, OSError, aiohttp.ClientError, ValueError) as e:
            if attempt == 0 and config.TRANSCRIBE_CMD and await transcribe_up(request.app):
                continue
            return web.json_response({"error": f"speech-to-text not reachable ({e.__class__.__name__}): is it running?"},
                                     status=502)


async def update(_):
    async def git(*args):
        p = await asyncio.create_subprocess_exec("git", "-C", str(config.REPO), *args, stdout=asyncio.subprocess.PIPE,
                                                 stderr=asyncio.subprocess.STDOUT, **config.OWN_CONSOLE)
        out = (await p.communicate())[0].decode("utf-8", "replace").strip()
        return p.returncode, out

    old = _RUNNING_COMMIT if _RUNNING_COMMIT is not None else (await git("rev-parse", "--short", "HEAD"))[1]
    code, out = await git("pull", "--ff-only", "-q")
    if code:
        return web.json_response({"error": out or "git pull failed"}, status=500)
    new = (await git("rev-parse", "--short", "HEAD"))[1]
    if new != old:
        asyncio.get_running_loop().call_later(0.5, restart_windows if config.WINDOWS else lambda: os.spawnlp(
            os.P_NOWAIT, "systemctl", "systemctl", "--user", "restart", "deck"))
    return web.json_response({"host": config.HOST_NAME, "old": old, "new": new, "restarting": new != old})


def restart_windows() -> None:
    if not os.environ.get("DECK_SUPERVISED"):
        uv = config.REPO.parent / "uv.exe"
        log_dir = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "deck"
        log_dir.mkdir(parents=True, exist_ok=True)
        with open(log_dir / "server.log", "a", encoding="utf-8") as log:
            subprocess.Popen([str(uv) if uv.exists() else "uv", "run", "--no-project", "--python", "3.12", "--with",
                              "aiohttp", "--with", "qrcode", "--with", "pywinpty", "python", "-m", "deck.server"],
                             cwd=config.REPO, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                             creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW)
    signal.raise_signal(signal.SIGINT)


async def get_screen(request):
    cfg = screen.screen()
    if cfg["enabled"] and access.via_tunnel(request) and not cfg["bridge"]:
        return web.json_response({"enabled": False, "why": "Screen over iroh needs \"bridge\" in vnc.json (docs/screen.md)"})
    return web.json_response(cfg)


async def vnc_up(lock: asyncio.Lock | None = None):
    async def start():
        if await asyncio.to_thread(screen.vnc_listening):
            return
        if not await asyncio.to_thread(screen.vnc_service, "on"):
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


async def pipe_vnc(request, bridge, lock: asyncio.Lock | None = None):
    import aiohttp
    await vnc_up(lock)
    try:
        up = await request.app["peer_http"].ws_connect(f"ws://{bridge}/{request.match_info['tail']}", protocols=("binary",),
                                                       max_msg_size=0)
    except (TimeoutError, aiohttp.ClientError, OSError):
        raise web.HTTPBadGateway(text="the VNC bridge isn't running") from None
    ws = web.WebSocketResponse(protocols=("binary",), max_msg_size=0)
    await ws.prepare(request)
    return await ws_pipe(ws, up)


async def vnc_bridge(request):
    bridge = screen.vnc_bridge()
    if not bridge or request.headers.get("Upgrade", "").lower() != "websocket":
        raise web.HTTPNotFound()
    vnc = request.app["vncstate"]
    lock = vnc.setdefault("lock", asyncio.Lock())
    vnc["streams"] += 1
    vnc["idle"] = float("inf")
    try:
        return await pipe_vnc(request, bridge, lock)
    finally:
        vnc["streams"] -= 1
        if vnc["streams"] <= 0:
            vnc["idle"] = time.time()


VNC_IDLE = 60


async def vnc_idle_loop(app):
    state = app["vncstate"]
    lock = state.setdefault("lock", asyncio.Lock())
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


PHONE_IDLE = 180


async def phone_screen(request):
    if request.method == "GET":
        return web.json_response(await asyncio.to_thread(screen.phone_screen))
    body = await read_json_obj(request)
    ps = request.app["phonestate"]
    if body.get("keep"):
        ps["seen"] = time.time()
        return web.json_response({"ok": True})
    lock = ps.setdefault("lock", asyncio.Lock())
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


async def phone_idle_loop(app):
    ps = app["phonestate"]
    lock = ps.setdefault("lock", asyncio.Lock())
    try:
        on = (await asyncio.to_thread(screen.phone_screen) or {}).get("on")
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
                        await asyncio.to_thread(screen.phone_screen, "off")
                    except (OSError, subprocess.SubprocessError, RuntimeError):
                        pass


async def phone_windows(request):
    if request.method == "GET":
        return web.json_response(await asyncio.to_thread(screen.phone_screen, "windows"))
    body = await read_json_obj(request)
    try:
        res = await asyncio.to_thread(screen.phone_screen, "move", int(body["hwnd"]), 1 if body.get("phone") else 0)
    except (KeyError, TypeError, ValueError, RuntimeError) as e:
        return bad_request(e)
    return web.json_response(res)


def routes() -> list:
    return [
        web.get("/api/settings", get_settings),
        web.put("/api/settings", put_settings),
        web.get("/api/models", all_models),
        web.get("/api/models/{kind}", agent_models),
        web.get("/api/hosts", get_hosts),
        web.get("/api/logins", get_logins),
        web.post("/api/logins/{tool}", start_login),
        web.get("/api/chrome", get_chrome),
        web.post("/api/chrome/signin", chrome_signin),
        web.post("/api/chrome/pane", chrome_pane_cmd),
        web.post("/api/transcribe", transcribe),
        web.get("/api/transcribe/models", transcribe_models),
        web.get("/ws/transcribe", transcribe_ws),
        web.post("/api/update", update),
        web.get("/api/screen", get_screen),
        web.get("/vnc/{tail:.*}", vnc_bridge),
        web.get("/api/screen/phone", phone_screen),
        web.post("/api/screen/phone", phone_screen),
        web.get("/api/screen/windows", phone_windows),
        web.post("/api/screen/windows", phone_windows),
        web.get("/", index),
        web.get("/sw.js", service_worker),
        web.post("/api/app/link", app_link),
        web.static("/static", STATIC),
    ]
