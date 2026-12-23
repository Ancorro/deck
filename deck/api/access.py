import asyncio
import io
import ipaddress
import json
import mimetypes
import os
import posixpath
import re
import shutil
import subprocess
import time
from typing import Any, cast
from urllib.parse import urlsplit

import aiohttp
import qrcode
import qrcode.image.svg
from aiohttp import web
from aiohttp.typedefs import Handler

from .. import auth, config, links, plugins, sessions, settings, shelf, site
from . import bad_request, host, read_json_obj
from . import sessions as sessions_api

OPEN = ("/", "/sw.js", "/api/me", "/api/pair/claim")
_WHOIS: dict[str, tuple[str, float]] = {}
STARTS = re.compile(
    r"/api/(agent|shell|bug|build|run(/[^/]+)?|logins/[^/]+|session-trash/[^/]+/restore|sessions/[^/]+/fork|move-in)"
)
WRITES = re.compile(
    r"/api/(buttons|settings|shelf(-arrange)?|board|devices|models/recent|pair/(start|claim|decide)|plugins/[^/]+/toggle)(/|$)"
)
SESSION_WRITES = re.compile(r"/api/(sessions|run|agent|bug|build|shell|session-trash|move-in)(/|$)")
COMPRESS = re.compile(r"text/|application/(json|javascript)|image/svg")


def via_tunnel(request: web.Request) -> bool:
    sock = request.transport and request.transport.get_extra_info("sockname")
    return bool(sock) and int(sock[1]) == config.TUNNEL_PORT


def allowed_origins() -> set[str]:
    extra = os.environ.get("DECK_ORIGINS", "")
    return {f"http://127.0.0.1:{config.PORT}", f"http://localhost:{config.PORT}", *filter(None, extra.split(","))}


def known_host(h: str) -> bool:
    try:
        name = urlsplit(f"//{h}").hostname or ""
    except ValueError:
        return False
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        pass
    origins = os.environ.get("DECK_ORIGINS", "").split(",")
    return name == "localhost" or any(o and urlsplit(o).hostname == name for o in origins) or name.endswith(".ts.net")


@web.middleware
async def origin_guard(request: web.Request, handler: Handler) -> web.StreamResponse:
    if not known_host(request.host):
        raise web.HTTPForbidden(text=f"host {request.host} not allowed (add its address to DECK_ORIGINS)")
    unsafe = (request.method not in ("GET", "HEAD") or "/ws/" in request.path
              or request.headers.get("Upgrade", "").lower() == "websocket")
    origin = request.headers.get("Origin")
    tunnel_page = via_tunnel(request) and origin == f"http://{request.host}" and request.host.startswith("127.0.0.1:")
    if unsafe and origin and origin not in request.app["origins"] and not tunnel_page:
        raise web.HTTPForbidden(text=f"origin {origin} not allowed")
    return await handler(request)


def is_local(request: web.Request) -> bool:
    if request.remote not in ("127.0.0.1", "::1") or via_tunnel(request):
        return False
    xff = request.headers.get("X-Forwarded-For")
    if xff is None:
        return "Tailscale-User-Login" not in request.headers
    own = {ip.strip() for ip in os.environ.get("DECK_LOCAL_IPS", "").split(",") if ip.strip()}
    return xff.split(",")[-1].strip() in own


def tailnet_device(ip: str) -> str:
    name, at = _WHOIS.get(ip, ("", 0.0))
    if time.time() - at < 3600:
        return name
    ts = shutil.which("tailscale") or r"C:\Program Files\Tailscale\tailscale.exe"
    try:
        out = subprocess.run([ts, "whois", "--json", ip], capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=3, **config.OWN_CONSOLE)
        name = str(json.loads(out.stdout)["Node"].get("ComputedName", "")) if out.returncode == 0 else ""
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
        name = ""
    if len(_WHOIS) >= 256:
        cutoff = time.time() - 3600
        for k in [k for k, (_, t) in _WHOIS.items() if t < cutoff]:
            _WHOIS.pop(k, None)
        while len(_WHOIS) >= 256:
            _WHOIS.pop(next(iter(_WHOIS)))
    _WHOIS[ip] = (name, time.time())
    return name


async def alocal_name(request: web.Request) -> str:
    if not is_local(request):
        return ""
    xff = request.headers.get("X-Forwarded-For")
    name = await asyncio.to_thread(tailnet_device, xff.split(",")[-1].strip()) if xff else ""
    return name if name and name.lower() != config.HOST_NAME.lower() else "this PC"


async def asender(request: web.Request, via: Any = None) -> str:
    dev = request.get("device", {}).get("name") or await alocal_name(request)
    if not dev and auth.is_host(request.headers.get("Authorization")):
        dev = request.headers.get("X-Deck-Device", "")
    return ", ".join(x for x in (str(dev)[:40], str(via or "")[:20]) if x)


def _hosting_block(request: web.Request) -> web.Response | None:
    if settings.flag("hosting", True):
        return None
    if via_tunnel(request):
        return web.json_response({"error": "this PC doesn't host sessions"}, status=403)
    if request.method == "POST" and STARTS.fullmatch(request.path):
        return web.json_response(
            {"error": "this PC doesn't host sessions: enable hosting in Settings to start sessions here"}, status=409)
    return None


@web.middleware
async def auth_guard(request: web.Request, handler: Handler) -> web.StreamResponse:
    if blocked := _hosting_block(request):
        return blocked
    p = request.path
    norm_static = posixpath.normpath(p).lower() if p.startswith("/static/") else ""
    is_apk = norm_static == "/static/deck.apk" or p.lower().rstrip("/").endswith("/deck.apk")
    if p in OPEN or (p.startswith("/static/") and not is_apk) or auth.is_host(request.headers.get("Authorization")) \
            or (norm_static == "/static/deck.apk" and host.app_link_ok(request.query.get("t", ""))):
        return await handler(request)
    dev = await asyncio.to_thread(auth.device_for, request.cookies.get(auth.COOKIE))
    if dev and not dev.get("pending"):
        request["device"] = dev
    if not (auth.enforced() or via_tunnel(request)) or is_local(request):
        return await handler(request)
    if not dev:
        return web.json_response({"error": "this device is not paired", "unpaired": True}, status=401)
    if dev.get("pending"):
        return web.json_response({"error": "waiting for approval", "pending": True}, status=403)
    return await handler(request)


@web.middleware
async def site_forward(request: web.Request, handler: Handler) -> web.StreamResponse:
    if request.method in ("POST", "PUT", "DELETE") and SESSION_WRITES.match(request.path):
        try:
            return await site_forward_(request, handler)
        finally:
            sessions_api.poke(request.app)
    return await site_forward_(request, handler)


def _no_writer() -> web.Response:
    return web.json_response({"error": "Deck's main copy is not reachable from this host right now; retry in a few seconds",
                              "retry": True}, status=503)


def _approver(request: web.Request) -> str:
    return str(request.get("device", {}).get("id") or ("host" if is_local(request) else "open"))


def _approver_for_request(request: web.Request) -> str:
    by = request.headers.get("X-Deck-Approver") if from_internal_host(request) else ""
    return by or _approver(request)


async def forward_to_writer(request: web.Request, data: bytes | None,
                            extra_headers: dict[str, str] | None = None) -> web.Response:
    w = site.writer()
    if not w or w.get("current"):
        return _no_writer()
    headers = {**auth.host_headers(), "X-Deck-Device": await asender(request),
               "X-Deck-Client-Host": request.host,
               "X-Forwarded-Proto": request.headers.get("X-Forwarded-Proto") or request.scheme,
               **(extra_headers or {})}
    if request.content_type and request.can_read_body:
        headers["Content-Type"] = request.headers["Content-Type"]
    try:
        async with request.app["peer_http"].request(request.method, settings.peer_url(w, request.path_qs),
                                                    data=data, headers=headers,
                                                    timeout=aiohttp.ClientTimeout(total=60, sock_connect=4)) as r:
            resp = web.Response(body=await r.read(), status=r.status,
                                content_type=r.headers.get("Content-Type", "application/json").split(";")[0])
            cookies = (r.headers.getall("Set-Cookie", []) if hasattr(r.headers, "getall")
                       else ([r.headers["Set-Cookie"]] if r.headers.get("Set-Cookie") else []))
            for c in cookies:
                resp.headers.add("Set-Cookie", c)
            return resp
    except (TimeoutError, aiohttp.ClientError, OSError):
        return _no_writer()


def from_internal_host(request: web.Request) -> bool:
    return auth.is_host(request.headers.get("Authorization")) and not request.headers.get("X-Deck-Proxy")


def _parse_obj(data: bytes | None) -> dict[str, Any]:
    body = json.loads(data or b"{}")
    if not isinstance(body, dict):
        raise ValueError("JSON object required")
    return cast(dict[str, Any], body)


async def _forward_settings(request: web.Request, data: bytes | None) -> web.Response:
    try:
        body = _parse_obj(data)
    except ValueError as e:
        return bad_request(e)
    local_part = {k: v for k, v in body.items() if k in site.PER_NODE}
    shared_part = {k: v for k, v in body.items() if k not in site.PER_NODE}
    saved = None
    if local_part:
        try:
            saved = await asyncio.to_thread(settings.save_settings, local_part)
        except ValueError as e:
            return bad_request(e)
    if not shared_part and local_part:
        return web.json_response(saved)
    return await forward_to_writer(request, json.dumps(shared_part).encode("utf-8"))


async def _prepare_forward_body(request: web.Request, data: bytes | None) -> bytes | None:
    if request.path == "/api/shelf/link":
        body = _parse_obj(data)
        body["info"] = await asyncio.to_thread(shelf.link_info, body)
        return json.dumps(body).encode("utf-8")
    if request.path == "/api/shelf/pin":
        body = _parse_obj(data)
        name = str(body.get("session", ""))
        if body.get("main") and body.get("folder") and await asyncio.to_thread(sessions.session_exists, name):
            await asyncio.to_thread(sessions.set_session_project, name, folder=str(body["folder"]))
        if name and "meta" not in body and (meta := await asyncio.to_thread(sessions.session_meta, name)):
            body["meta"] = meta
        return json.dumps(body).encode("utf-8")
    if (m := re.fullmatch(r"/api/shelf/([^/]+)/text", request.path)) and request.method == "PUT":
        body = _parse_obj(data)
        if patch := await asyncio.to_thread(shelf.edit_local_linked, m[1], str(body.get("text", ""))):
            body["file_patch"] = patch
            return json.dumps(body).encode("utf-8")
    if (m := re.fullmatch(r"/api/plugins/([^/]+)/toggle", request.path)) and request.method == "POST":
        body = _parse_obj(data)
        if not body.get("enabled"):
            await plugins.stop_plugin(m[1])
        plugins.invalidate_cache()
    return data


async def site_forward_(request: web.Request, handler: Handler) -> web.StreamResponse:
    if request.method not in ("POST", "PUT", "DELETE") or not WRITES.match(request.path) \
            or site.role() == "writer" or from_internal_host(request):
        return await handler(request)
    data = await request.read() or None
    if request.path == "/api/settings" and request.method == "PUT":
        return await _forward_settings(request, data)
    extra: dict[str, str] = {}
    if request.path in ("/api/pair/start", "/api/pair/decide"):
        extra["X-Deck-Approver"] = _approver(request)
        if request.path == "/api/pair/start":
            resp = await forward_to_writer(request, data, extra)
            if resp.status == 200 and isinstance(resp.body, (bytes, bytearray)) and resp.body:
                try:
                    payload = json.loads(resp.body)
                    if isinstance(payload, dict):
                        meta = await asyncio.to_thread(_local_pair_meta)
                        return web.json_response(cast(dict[str, Any], payload) | meta)
                except ValueError:
                    pass
            return resp
    try:
        data = await _prepare_forward_body(request, data)
    except ValueError as e:
        return bad_request(e)
    return await forward_to_writer(request, data, extra)


@web.middleware
async def revalidate(request: web.Request, handler: Handler) -> web.StreamResponse:
    resp = await handler(request)
    if not resp.prepared:
        resp.headers.setdefault("X-Frame-Options", "DENY")
        csp = resp.headers.get("Content-Security-Policy", "")
        if not csp:
            resp.headers["Content-Security-Policy"] = "frame-ancestors 'none'"
        elif "frame-ancestors" not in csp.lower():
            resp.headers["Content-Security-Policy"] = f"{csp}; frame-ancestors 'none'"
    if request.path == "/" or request.path.startswith("/static/"):
        resp.headers["Cache-Control"] = "no-cache"
    elif request.path.startswith("/api/"):
        resp.headers["X-Deck-Assets"] = host.assets_version()
    ctype = mimetypes.guess_type(request.path)[0] if isinstance(resp, web.FileResponse) else resp.content_type
    cond_file = isinstance(resp, web.FileResponse) and ("If-None-Match" in request.headers
                                                        or "If-Modified-Since" in request.headers)
    if not resp.prepared and resp.status == 200 and not cond_file and COMPRESS.match(ctype or "") \
            and "gzip" in request.headers.get("Accept-Encoding", "") and "Range" not in request.headers:
        resp.enable_compression(web.ContentCoding.gzip)
    return resp


async def get_me(request: web.Request) -> web.Response:
    dev = await asyncio.to_thread(auth.device_for, request.cookies.get(auth.COOKIE), False)
    local = is_local(request)
    return web.json_response({"enforced": (auth.enforced() or via_tunnel(request)) and not local, "local": local,
                              "device": dev and {k: dev[k] for k in ("id", "name")},
                              "pending": bool(dev and dev.get("pending"))})


def _local_pair_meta() -> dict[str, Any]:
    iroh = links.iroh_id() or None
    url = next((h["url"] for h in settings.hosts()["hosts"] if h["current"]), None)
    return {"iroh": iroh, "name": config.HOST_NAME, "url": url}


async def pair_start(request: web.Request) -> web.Response:
    code = await asyncio.to_thread(auth.new_code, _approver_for_request(request))
    meta = await asyncio.to_thread(_local_pair_meta)
    return web.json_response(code | meta)


async def pair_claim(request: web.Request) -> web.Response:
    body = await read_json_obj(request)
    try:
        token = await asyncio.to_thread(auth.claim, str(body.get("code", "")), str(body.get("name", "")))
    except ValueError as e:
        return bad_request(e)
    resp = web.json_response({"ok": True})
    if from_internal_host(request) and request.headers.get("X-Deck-Client-Host"):
        chost = request.headers["X-Deck-Client-Host"].split(":")[0]
        secure = request.headers.get("X-Forwarded-Proto", "").lower() == "https" or chost not in ("127.0.0.1", "localhost")
    else:
        local = request.host.split(":")[0] in ("127.0.0.1", "localhost")
        secure = not local or request.headers.get("X-Forwarded-Proto", "").lower() == "https"
    resp.set_cookie(auth.COOKIE, token, max_age=10 * 365 * 86400, httponly=True, secure=secure, samesite="Strict")
    return resp


async def pair_pending(request: web.Request) -> web.Response:
    return web.json_response({"device": await asyncio.to_thread(auth.pending, request.query.get("code", ""))})


async def pair_decide(request: web.Request) -> web.Response:
    body = await read_json_obj(request)
    try:
        await asyncio.to_thread(auth.decide, str(body.get("code", "")), _approver_for_request(request),
                                bool(body.get("allow")))
    except ValueError as e:
        return bad_request(e)
    return web.json_response({"ok": True})


def _make_qr_svg(url: str) -> bytes:
    img = cast(Any, qrcode).make(url, image_factory=qrcode.image.svg.SvgPathImage, border=2)
    buf = io.BytesIO()
    img.save(buf)
    return buf.getvalue()


async def pair_qr(request: web.Request) -> web.Response:
    svg = await asyncio.to_thread(_make_qr_svg, request.query.get("url", ""))
    return web.Response(body=svg, content_type="image/svg+xml")


async def get_devices(request: web.Request) -> web.Response:
    me = request.get("device", {}).get("id")
    return web.json_response([d | {"me": d["id"] == me} for d in await asyncio.to_thread(auth.devices)])


async def del_device(request: web.Request) -> web.Response:
    await asyncio.to_thread(auth.remove, request.match_info["id"])
    return web.json_response({"ok": True})


def routes() -> list[web.RouteDef]:
    return [
        web.get("/api/me", get_me),
        web.post("/api/pair/start", pair_start),
        web.post("/api/pair/claim", pair_claim),
        web.get("/api/pair/pending", pair_pending),
        web.post("/api/pair/decide", pair_decide),
        web.get("/api/pair/qr.svg", pair_qr),
        web.get("/api/devices", get_devices),
        web.delete("/api/devices/{id}", del_device),
    ]
