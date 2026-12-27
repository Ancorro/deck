"""Mirrors of this host's `tailscale serve` sites over the iroh tunnel, for paired devices only.

`/mirror` lists them. `/mirror/<port>/<path>` signs the browser in to `http://s<port>.localhost:<tunnel port>`,
a separate origin, so a mirrored page never sees Deck's cookie or API.
"""
import asyncio
import html
import json
import re
import secrets
import shutil
import subprocess
import time
from collections.abc import Callable
from typing import Any, cast
from urllib.parse import urlencode, urlsplit

import aiohttp
from aiohttp import web
from aiohttp.typedefs import Handler
from multidict import CIMultiDict
from yarl import URL

from ..core import auth, config, settings
from . import identity, ws_close_timeout, ws_pipe

COOKIE = "deck_mirror"
ENTER = "/.deck-mirror"
_HOST = re.compile(r"s(\d{1,5})\.localhost(?::(\d{1,5}))?")
_HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer", "transfer-encoding",
        "upgrade", "host", "content-length", "content-encoding", "accept-encoding"}
_SITES_TTL = 5.0
_TICKET_TTL = 60.0
_MAX_KEPT = 256
_REWRITE = ("text/html", "text/css", "text/javascript", "application/javascript", "application/json")
_MAX_REWRITE = 8 * 1024 * 1024
_sites: tuple[float, dict[int, dict[str, Any]]] = (0.0, {})
_tickets: dict[str, tuple[float, str, int]] = {}
_logins: dict[str, tuple[str, int]] = {}


def parse_serve(status: dict[str, Any]) -> dict[int, dict[str, Any]]:
    """Port -> {host, mounts} for every served web site except Deck itself."""
    out: dict[int, dict[str, Any]] = {}
    own = {config.PORT, config.TUNNEL_PORT}
    foreground = cast(dict[str, dict[str, Any]], status.get("Foreground") or {})
    for block in [status, *foreground.values()]:
        for hostport, web_conf in cast(dict[str, dict[str, Any]], block.get("Web") or {}).items():
            name, _, port = str(hostport).rpartition(":")
            mounts: dict[str, str] = {}
            for mount, handler in cast(dict[str, dict[str, Any]], web_conf.get("Handlers") or {}).items():
                if proxy := handler.get("Proxy"):
                    mounts[mount] = str(proxy).rstrip("/")
                elif handler.get("Path"):
                    mounts[mount] = f"https://{hostport}{mount}".rstrip("/")
            if port.isdigit() and mounts and not any(urlsplit(t).port in own for t in mounts.values()):
                out[int(port)] = {"host": name, "mounts": mounts}
    return out


def _read_sites() -> dict[int, dict[str, Any]]:
    ts = shutil.which("tailscale") or r"C:\Program Files\Tailscale\tailscale.exe"
    try:
        r = subprocess.run([ts, "serve", "status", "--json"], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=5, **config.OWN_CONSOLE)
        return parse_serve(cast(dict[str, Any], json.loads(r.stdout or "{}"))) if r.returncode == 0 else {}
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return {}


async def sites() -> dict[int, dict[str, Any]]:
    global _sites
    if time.monotonic() - _sites[0] > _SITES_TTL or not _sites[0]:
        _sites = (time.monotonic(), await asyncio.to_thread(_read_sites))
    return _sites[1]


def target(site: dict[str, Any], path: str) -> str | None:
    """Upstream URL for a raw path: the longest mount that holds it, as `tailscale serve` picks it."""
    for mount, base in sorted(cast(dict[str, str], site["mounts"]).items(), key=lambda m: -len(m[0])):
        stem = mount.rstrip("/")
        if path == stem or path.startswith(stem + "/"):
            return base + (path[len(stem):] or "/")
    return None


async def address(request: web.Request, url: str) -> dict[str, str] | None:
    """The mirror of a served site's URL for a browser on the tunnel, and the origin that mirror has."""
    u = URL(url)
    site = (await sites()).get(u.port or 0)
    if not site or site["host"] != u.host:
        return None
    where = request.host.rpartition(":")[2]
    return {"url": f"/mirror/{u.port}{u.raw_path_qs}", "origin": f"http://s{u.port}.localhost:{where}"}


def _safe_path(raw: str) -> str:
    path = "/" + raw.lstrip("/\\")
    return path if not re.search(r"[\\\x00-\x1f]", path) else "/"


def _keep(d: dict[str, Any], key: str, value: Any) -> None:
    while len(d) >= _MAX_KEPT:
        d.pop(next(iter(d)))
    d[key] = value


def _page(title: str, body: str, status: int = 200) -> web.Response:
    return web.Response(status=status, content_type="text/html", headers={"Cache-Control": "no-store"}, text=(
        "<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
        f"<title>{html.escape(title)}</title><style>body{{font:16px system-ui;max-width:40rem;margin:2rem auto;"
        "padding:0 1rem;color-scheme:light dark}li{margin:.6rem 0}small{opacity:.7}</style>"
        f"<h1>{html.escape(title)}</h1>{body}"))


def unpaired(request: web.Request) -> web.Response:
    """Deck's cookie is SameSite=Strict, so a link from another site arrives without it: reload once from here."""
    if "again" not in request.query:
        url = json.dumps(str(request.rel_url.update_query(again="1"))).replace("<", "\\u003c")
        return _page("Opening…", f"<script>location.replace({url})</script>")
    return _page("Pair this browser first",
                 "<p><a href='/'>Open Deck here and pair it</a>, then open this link again.</p>", 401)


async def _answers(request: web.Request, site: dict[str, Any]) -> bool:
    mount = min(site["mounts"], key=len)
    try:
        async with request.app["peer_http"].get(target(site, mount), allow_redirects=False,
                                                timeout=aiohttp.ClientTimeout(total=3)):
            return True
    except (TimeoutError, aiohttp.ClientError, OSError):
        return False


async def list_page(request: web.Request) -> web.Response:
    found = sorted((await sites()).items())
    up = await asyncio.gather(*(_answers(request, s) for _, s in found))
    rows = "".join(
        f"<li><a href='/mirror/{p}{html.escape(min(s['mounts'], key=len))}'>{html.escape(s['host'])}:{p}</a>"
        f"{'' if ok else ' <small>not running</small>'}</li>" for (p, s), ok in zip(found, up, strict=True))
    return _page(f"{config.HOST_NAME} sites over iroh",
                 f"<ul><li><a href='/'>Deck</a></li>{rows}</ul>")


async def open_site(request: web.Request) -> web.Response:
    port = int(request.match_info["port"])
    if port not in await sites():
        return _page("Not served", f"<p>Nothing is served on port {port} now. <a href='/mirror'>See the list</a>.</p>", 404)
    device = request.cookies.get(auth.COOKIE, "")
    if not device or not request.host.startswith("127.0.0.1:"):
        return _page("Open this over iroh", "<p>Mirror links work on the tunnel address, http://127.0.0.1.</p>", 400)
    ticket = secrets.token_urlsafe(32)
    _keep(_tickets, ticket, (time.monotonic() + _TICKET_TTL, device, port))
    raw = request.rel_url.raw_path.split("/", 3)
    query = request.rel_url.without_query_params("again").raw_query_string
    to = _safe_path(raw[3] if len(raw) > 3 else "") + (f"?{query}" if query else "")
    where = request.host.rpartition(":")[2]
    enter = f"{ENTER}?{urlencode({'t': ticket, 'to': to})}"
    raise web.HTTPFound(f"http://s{port}.localhost:{where}{enter}", headers={"Cache-Control": "no-store"})


def _enter(request: web.Request, port: int) -> web.Response:
    until, device, for_port = _tickets.pop(request.query.get("t", ""), (0.0, "", 0))
    if for_port != port or until < time.monotonic():
        return _page("Link expired", "<p>Open the mirror link again.</p>", 403)
    login = secrets.token_urlsafe(32)
    _keep(_logins, login, (device, port))
    resp = web.Response(status=302, headers={"Location": _safe_path(request.query.get("to", "/")),
                                             "Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
    if request.headers.get("Sec-Fetch-Dest") == "iframe":
        # Inside Deck's page this site is third-party: a Lax cookie would be dropped. Partitioned keeps it to Deck's page.
        resp.headers["Set-Cookie"] = f"{COOKIE}={login}; HttpOnly; Path=/; Secure; SameSite=None; Partitioned"
    else:
        resp.set_cookie(COOKIE, login, httponly=True, samesite="Lax", path="/")
    return resp


async def _signed_in(request: web.Request, port: int) -> bool:
    device, for_port = _logins.get(request.cookies.get(COOKIE, ""), ("", 0))
    if for_port != port:
        return False
    dev = await asyncio.to_thread(auth.device_for, device)
    return bool(dev and not dev.get("pending"))


def _up_headers(request: web.Request, public: str) -> dict[str, str]:
    drop = _HOP | {"cookie", "origin", "referer", "authorization"} | {
        h.lower() for h in request.headers if h.lower().startswith(("sec-websocket", "x-forwarded", "tailscale-", "x-deck"))}
    out = {k: v for k, v in request.headers.items() if k.lower() not in drop}
    if auth_header := request.headers.get("Authorization"):
        out["Authorization"] = auth_header
    if cookies := "; ".join(f"{k}={v}" for k, v in request.cookies.items() if k != COOKIE):
        out["Cookie"] = cookies
    if "Origin" in request.headers:
        out["Origin"] = f"https://{public}"
    # 192.0.2.1 (a reserved address) marks the visitor as remote to sites that trust local callers.
    return {**out, "X-Forwarded-For": "192.0.2.1", "Host": public, "X-Forwarded-Host": public, "X-Forwarded-Proto": "https"}


def rewrite_links(text: str, host: str, served: dict[int, dict[str, Any]], where: str, here: int) -> str:
    """Point absolute links to this host's served sites at their mirrors."""
    def sub(m: re.Match[str]) -> str:
        port = int(m[1] or 443)
        if port == here:
            return f"http://s{port}.localhost:{where}"
        return f"http://127.0.0.1:{where}/mirror/{port}" if port in served else m[0]
    return re.sub(rf"https://{re.escape(host)}(?::(\d+))?(?![\w.:-])", sub, text)


async def _ws(request: web.Request, url: str, headers: dict[str, str]) -> web.StreamResponse:
    protos = tuple(p.strip() for p in request.headers.get("Sec-WebSocket-Protocol", "").split(",") if p.strip())
    try:
        up = await request.app["peer_http"].ws_connect(re.sub(r"^http", "ws", url), headers=headers, heartbeat=25,
                                                       max_msg_size=0, protocols=protos, timeout=ws_close_timeout(5))
    except (TimeoutError, aiohttp.ClientError, OSError):
        raise web.HTTPBadGateway(text="this site is not running") from None
    ws = web.WebSocketResponse(heartbeat=25, max_msg_size=0, protocols=(up.protocol,) if up.protocol else ())
    await ws.prepare(request)
    return await ws_pipe(ws, up)


def _down_headers(r: aiohttp.ClientResponse, link: Callable[[str], str]) -> CIMultiDict[str]:
    out: CIMultiDict[str] = CIMultiDict()
    for k, v in r.headers.items():
        low = k.lower()
        if low == "set-cookie":
            if v.split("=", 1)[0].strip() != COOKIE:
                out.add(k, re.sub(r";\s*(secure|domain=[^;]*)(?=;|$)", "", v, flags=re.I))
        elif low not in _HOP and low != "strict-transport-security":
            out.add(k, link(v) if low in ("location", "content-security-policy", "access-control-allow-origin") else v)
    return out


async def _relay(request: web.Request, port: int, served: dict[int, dict[str, Any]], where: str) -> web.StreamResponse:
    site = served[port]
    url = target(site, request.rel_url.raw_path)
    if url is None:
        raise web.HTTPNotFound()
    if request.rel_url.raw_query_string:
        url += f"?{request.rel_url.raw_query_string}"
    headers = _up_headers(request, site["host"] if port == 443 else f"{site['host']}:{port}")
    if request.headers.get("Upgrade", "").lower() == "websocket":
        return await _ws(request, url, headers)

    def link(text: str) -> str:
        return rewrite_links(text, site["host"], served, where, port)

    resp: web.StreamResponse | None = None
    try:
        async with request.app["peer_http"].request(
            request.method, URL(url, encoded=True), headers=headers, allow_redirects=False,
            data=request.content if request.can_read_body else None,
            timeout=aiohttp.ClientTimeout(total=None, sock_connect=5, sock_read=300),
        ) as r:
            out = _down_headers(r, link)
            size = int(r.headers.get("Content-Length") or 0)
            if r.content_type in _REWRITE and r.status != 206 and size <= _MAX_REWRITE and request.method != "HEAD":
                body = await r.read()
                try:
                    body = link(body.decode("utf-8")).encode("utf-8")
                except UnicodeDecodeError:
                    pass
                return web.Response(status=r.status, body=body, headers=out)
            resp = web.StreamResponse(status=r.status, headers=out)
            await resp.prepare(request)
            async for chunk in r.content.iter_any():
                await resp.write(chunk)
            await resp.write_eof()
            return resp
    except (TimeoutError, aiohttp.ClientError, OSError):
        if resp is not None:
            raise
        return _page("Not running", f"<p>{html.escape(site['host'])}:{port} is not answering.</p>", 502)


@web.middleware
async def guard(request: web.Request, handler: Handler) -> web.StreamResponse:
    m = _HOST.fullmatch(request.host)
    if not m:
        return await handler(request)
    if not identity.via_tunnel(request) or not settings.flag("hosting", True):
        raise web.HTTPForbidden(text="mirrors open over the iroh tunnel only")
    port, where = int(m[1]), m[2] or "80"
    if request.path == ENTER and request.method == "GET":
        return _enter(request, port)
    origin = request.headers.get("Origin")
    unsafe = request.method not in ("GET", "HEAD") or request.headers.get("Upgrade", "").lower() == "websocket"
    if unsafe and origin and origin != f"http://{request.host}":
        raise web.HTTPForbidden(text=f"origin {origin} not allowed")
    if not await _signed_in(request, port):
        if request.method == "GET" and request.headers.get("Sec-Fetch-Dest", "document") == "document":
            raise web.HTTPFound(f"http://127.0.0.1:{where}/mirror/{port}{request.rel_url}")
        return web.Response(status=401, text="open this site from its mirror link again")
    served = await sites()
    if port not in served:
        return _page("Not served", f"<p>Nothing is served on port {port} now.</p>", 404)
    return await _relay(request, port, served, where)


def routes() -> list[web.RouteDef]:
    return [
        web.get("/mirror", list_page),
        web.get("/mirror/", list_page),
        web.get(r"/mirror/{port:\d{1,5}}", open_site),
        web.get(r"/mirror/{port:\d{1,5}}/{tail:.*}", open_site),
    ]
