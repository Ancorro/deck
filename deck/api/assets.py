"""The page itself: its files, their version, the service worker and links to the phone app."""
import asyncio
import hashlib
import secrets
import time
from html import escape as html_escape
from pathlib import Path

from aiohttp import web

from ..core import bundled, config

STATIC = Path(__file__).resolve().parent.parent / "static"
APP_PARTS = STATIC / "app"
PLUGIN_PAGES = {b.id: b.page for b in bundled.found() if b.page}
_assets: tuple[float, str] = (0.0, "")
_index_cache: tuple[str, str, tuple[str, int, int], str] | None = None
APP_LINK_TTL = 600
NOT_PAGE = {".apk", ".part"}
_app_links: dict[str, float] = {}


def assets_version() -> str:
    """Newest page file's time; open pages reload when it changes, so a phone app being copied in must not count."""
    global _assets
    now = time.time()
    if now - _assets[0] < 10.0 and _assets[1]:
        return _assets[1]
    files = [f for d in (STATIC, APP_PARTS, *PLUGIN_PAGES.values()) if d.is_dir() for f in d.iterdir()
             if f.suffix not in NOT_PAGE and f.is_file()]
    _assets = (now, str(max((int(f.stat().st_mtime) for f in files), default=0)))
    return _assets[1]


def _render_index(v: str, hname: str) -> str:
    global _index_cache
    idx_path = STATIC / "index.html"
    try:
        st = idx_path.stat()
        sig = (str(idx_path), st.st_mtime_ns, st.st_size)
    except OSError:
        sig = (str(idx_path), -1, -1)
    if _index_cache is not None and _index_cache[:3] == (v, hname, sig):
        return _index_cache[3]
    metas = f'<meta charset="utf-8">\n<meta name="deck-assets" content="{v}">\n<meta name="deck-host" content="{hname}">'
    html = idx_path.read_text(encoding="utf-8").replace('<meta charset="utf-8">', metas, 1)
    for name in ("style.css", "app/14-start.js", "screen.js", "icon.svg", "manifest.webmanifest"):
        html = html.replace(f'"/static/{name}"', f'"/static/{name}?v={v}"')
    _index_cache = (v, hname, sig, html)
    return html


async def index(_request: web.Request) -> web.Response:
    v, hname = assets_version(), html_escape(config.HOST_NAME)
    return web.Response(text=await asyncio.to_thread(_render_index, v, hname), content_type="text/html")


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


def routes() -> list[web.AbstractRouteDef]:
    return [
        web.get("/", index),
        web.get("/sw.js", service_worker),
        web.post("/api/app/link", app_link),
        *(web.static(f"/static/plugins/{pid}", folder) for pid, folder in PLUGIN_PAGES.items()),
        web.static("/static", STATIC),
    ]
