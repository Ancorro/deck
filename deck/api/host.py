"""Host settings, models, logins, updates, static UI pages, and APK links."""
import asyncio
import hashlib
import os
import secrets
import signal
import subprocess
import sys
import time
from html import escape as html_escape
from pathlib import Path
from typing import Any, cast

import aiohttp
from aiohttp import web

from .. import agents, auth, chrome_pane, chrome_window, config, logins, sessions, settings, site, store
from . import access, bad_request, read_json_obj

STATIC = Path(__file__).resolve().parent.parent / "static"
APP_PARTS = STATIC / "app"
_ASSETS_CACHE: dict[str, Any] = {"at": 0.0, "v": ""}
_INDEX_CACHE: store.FileCache[str] = store.FileCache()
APP_LINK_TTL = 600
_app_links: dict[str, float] = {}
_running_commit: str | None = None


def assets_version() -> str:
    now, key = time.time(), str(STATIC)
    if now - float(_ASSETS_CACHE["at"]) < 2.0 and _ASSETS_CACHE.get("key") == key and _ASSETS_CACHE["v"]:
        return str(_ASSETS_CACHE["v"])
    files = [f for d in (STATIC, APP_PARTS) if d.is_dir() for f in d.iterdir() if f.is_file()]
    v = str(max((int(f.stat().st_mtime) for f in files), default=0))
    _ASSETS_CACHE.update(at=now, v=v, key=key)
    return v


def _read_index() -> str:
    return _INDEX_CACHE.get(STATIC / "index.html", lambda p: p.read_text(encoding="utf-8"))


async def index(_request: web.Request) -> web.Response:
    v, hname = assets_version(), html_escape(config.HOST_NAME)
    metas = f'<meta charset="utf-8">\n<meta name="deck-assets" content="{v}">\n<meta name="deck-host" content="{hname}">'
    html = (await asyncio.to_thread(_read_index)).replace('<meta charset="utf-8">', metas, 1)
    for name in ("style.css", "app/14-start.js", "screen.js", "icon.svg", "manifest.webmanifest"):
        html = html.replace(f'"/static/{name}"', f'"/static/{name}?v={v}"')
    return web.Response(text=html, content_type="text/html")


async def service_worker(_request: web.Request) -> web.FileResponse:
    return web.FileResponse(STATIC / "sw.js", headers={"Cache-Control": "no-cache", "Content-Type": "text/javascript"})


def _prune_app_links(now: float) -> None:
    for h in [k for k, exp in _app_links.items() if exp < now]:
        _app_links.pop(h, None)


def app_link_ok(token: str) -> bool:
    _prune_app_links(time.time())
    return bool(token) and hashlib.sha256(token.encode()).hexdigest() in _app_links


async def app_link(request: web.Request) -> web.Response:
    if not (STATIC / "deck.apk").exists():
        msg = "no app build on this host (app/build.sh, or a release's APK at deck/static/deck.apk)"
        return web.json_response({"error": msg}, status=404)
    now = time.time()
    _prune_app_links(now)
    while len(_app_links) >= 256:
        _app_links.pop(next(iter(_app_links)))
    token = secrets.token_urlsafe(24)
    _app_links[hashlib.sha256(token.encode()).hexdigest()] = now + APP_LINK_TTL
    scheme = request.headers.get("X-Forwarded-Proto") or request.scheme
    return web.json_response({"url": f"{scheme}://{request.host}/static/deck.apk?t={token}", "expires": APP_LINK_TTL})


def git_head() -> str:
    try:
        r = subprocess.run(["git", "-C", str(config.REPO), "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=5, **config.OWN_CONSOLE)
        return r.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def running_commit() -> str:
    global _running_commit
    if _running_commit is None:
        _running_commit = git_head()
    return _running_commit


def _settings_payload() -> dict[str, Any]:
    s = settings.settings()
    return {**s, "fresh": not settings.settings_path().exists(),
            "agents": agents.agents_installed(), "agent_specs": agents.client_specs(),
            "notesname": config.NOTES.name, "transcribe": bool(config.TRANSCRIBE_URL),
            "computer": bool(agents.computer_config())}


async def get_settings(_request: web.Request) -> web.Response:
    return web.json_response(await asyncio.to_thread(_settings_payload))


async def put_settings(request: web.Request) -> web.Response:
    body = await read_json_obj(request)
    try:
        saved = await asyncio.to_thread(settings.save_settings, body)
    except ValueError as e:
        return bad_request(e)
    return web.json_response(saved)


async def all_models(request: web.Request) -> web.Response:
    return web.json_response(await agents.all_models_payload(fresh=request.query.get("fresh") == "1"))


async def agent_models(request: web.Request) -> web.Response:
    payload, status = await agents.agent_models_payload(
        request.match_info["kind"], request.app["peer_http"], here=request.query.get("here") == "1",
    )
    return web.json_response(payload, status=status)


async def get_logins(request: web.Request) -> web.Response:
    fresh = request.query.get("fresh") == "1"
    if request.query.get("here") == "1" or not auth.host_key():
        return web.json_response(await asyncio.to_thread(logins.status, fresh))

    async def ask(name: str) -> tuple[str, list[dict[str, Any]] | None]:
        h = site.host_of(name)
        if (h and h.get("current")) or (not h and name == config.HOST_NAME):
            return name, await asyncio.to_thread(logins.status, fresh)
        if not h or not h.get("url"):
            return name, None
        q = "?here=1&fresh=1" if fresh else "?here=1"
        try:
            async with request.app["peer_http"].get(
                f"{str(h['url']).rstrip('/')}/api/logins{q}",
                headers={"Authorization": f"Bearer {auth.host_key()}"},
                timeout=aiohttp.ClientTimeout(total=50, sock_connect=3),
            ) as r:
                data = await r.json() if r.status == 200 else None
                return name, cast(list[dict[str, Any]], data) if isinstance(data, list) else None
        except (TimeoutError, aiohttp.ClientError, OSError, ValueError):
            return name, None

    names = site.order() or [config.HOST_NAME]
    got = [(name, items) for name, items in await asyncio.gather(*map(ask, names)) if items]
    return web.json_response(logins.merge(got))


async def start_login(request: web.Request) -> web.Response:
    try:
        key = await asyncio.to_thread(logins.login_key, request.match_info["tool"])
        return web.json_response({"session": await asyncio.to_thread(sessions.start_run, key)})
    except ValueError as e:
        return bad_request(e)


def _this_pc(request: web.Request) -> None:
    """The Deck Chrome window is this PC's own: only its own browser may drive it."""
    if not access.is_local(request):
        raise web.HTTPForbidden()


async def get_chrome(request: web.Request) -> web.Response:
    """The Deck Chrome window's sign-in state (deck/chrome_window.py), for Settings → General → Logins."""
    _this_pc(request)
    return web.json_response(await asyncio.to_thread(chrome_window.status))


async def chrome_signin(request: web.Request) -> web.Response:
    _this_pc(request)
    try:
        await asyncio.to_thread(chrome_window.open_signin)
    except ValueError as e:
        return bad_request(e)
    return web.json_response({"ok": True})


async def chrome_pane_cmd(request: web.Request) -> web.Response:
    """Control the embedded Chrome Web pane inside the Deck Chrome app window (Windows)."""
    _this_pc(request)
    try:
        return web.json_response(await chrome_pane.handle(await read_json_obj(request)))
    except ValueError as e:
        return bad_request(e)


async def get_hosts(_request: web.Request) -> web.Response:
    return web.json_response(settings.hosts())


async def update(_request: web.Request) -> web.Response:
    async def git(*args: str) -> tuple[int | None, str]:
        p = await asyncio.create_subprocess_exec("git", "-C", str(config.REPO), *args, stdout=asyncio.subprocess.PIPE,
                                                 stderr=asyncio.subprocess.STDOUT, **config.OWN_CONSOLE)
        out = (await p.communicate())[0].decode("utf-8", "replace").strip()
        return p.returncode, out

    old = _running_commit if _running_commit is not None else (await git("rev-parse", "--short", "HEAD"))[1]
    code, out = await git("pull", "--ff-only", "-q")
    if code:
        return web.json_response({"error": out or "git pull failed"}, status=500)
    new = (await git("rev-parse", "--short", "HEAD"))[1]
    if new != old:
        def _restart_unix() -> None:
            if sys.platform != "win32":
                os.spawnlp(os.P_NOWAIT, "systemctl", "systemctl", "--user", "restart", "deck")
        asyncio.get_running_loop().call_later(0.5, restart_windows if config.WINDOWS else _restart_unix)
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


def routes() -> list[web.AbstractRouteDef]:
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
        web.post("/api/update", update),
        web.get("/", index),
        web.get("/sw.js", service_worker),
        web.post("/api/app/link", app_link),
        web.static("/static", STATIC),
    ]
