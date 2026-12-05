"""Access middlewares (origin, pairing auth, follower forwarding, cache/gzip) and device pairing routes."""
import asyncio
import ipaddress
import json
import mimetypes
import os
import posixpath
import re
import shutil
import subprocess
import time
from urllib.parse import urlsplit

from aiohttp import web

from .. import auth, config, sessions, settings, shelf, site
from . import bad_request, host, read_json_obj


def via_tunnel(request) -> bool:
    sock = request.transport and request.transport.get_extra_info("sockname")
    return bool(sock) and sock[1] == config.TUNNEL_PORT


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
    origins = {urlsplit(o).hostname for o in os.environ.get("DECK_ORIGINS", "").split(",") if o}
    return name in ("localhost", *origins) or name.endswith(".ts.net")


@web.middleware
async def origin_guard(request, handler):
    if not known_host(request.host):
        raise web.HTTPForbidden(text=f"host {request.host} not allowed (add its address to DECK_ORIGINS)")
    unsafe = (request.method not in ("GET", "HEAD") or "/ws/" in request.path
              or request.headers.get("Upgrade", "").lower() == "websocket")
    origin = request.headers.get("Origin")
    tunnel_page = via_tunnel(request) and origin == f"http://{request.host}" and request.host.startswith("127.0.0.1:")
    if unsafe and origin and origin not in request.app["origins"] and not tunnel_page:
        raise web.HTTPForbidden(text=f"origin {origin} not allowed")
    return await handler(request)


def is_local(request) -> bool:
    if request.remote not in ("127.0.0.1", "::1") or via_tunnel(request):
        return False
    xff = request.headers.get("X-Forwarded-For")
    if xff is None:
        return "Tailscale-User-Login" not in request.headers
    own = {ip.strip() for ip in os.environ.get("DECK_LOCAL_IPS", "").split(",") if ip.strip()}
    return xff.split(",")[-1].strip() in own


OPEN = ("/", "/sw.js", "/api/me", "/api/pair/claim")
_WHOIS: dict[str, tuple[str, float]] = {}


def tailnet_device(ip: str) -> str:
    name, at = _WHOIS.get(ip, ("", 0))
    if time.time() - at < 3600:
        return name
    ts = shutil.which("tailscale") or r"C:\Program Files\Tailscale\tailscale.exe"
    try:
        out = subprocess.run([ts, "whois", "--json", ip], capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=3, **config.OWN_CONSOLE)
        name = json.loads(out.stdout)["Node"].get("ComputedName", "") if out.returncode == 0 else ""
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


def _format_local_name(name: str) -> str:
    return name if name and name.lower() != config.HOST_NAME.lower() else "this PC"


async def alocal_name(request) -> str:
    if not is_local(request):
        return ""
    xff = request.headers.get("X-Forwarded-For")
    name = await asyncio.to_thread(tailnet_device, xff.split(",")[-1].strip()) if xff else ""
    return _format_local_name(name)


async def asender(request, via=None) -> str:
    dev = request.get("device", {}).get("name") or await alocal_name(request)
    if not dev and auth.is_host(request.headers.get("Authorization")):
        dev = request.headers.get("X-Deck-Device", "")
    return ", ".join(x for x in (str(dev)[:40], str(via or "")[:20]) if x)


STARTS = re.compile(r"/api/(agent|shell|bug|build|run(/[^/]+)?|logins/[^/]+|session-trash/[^/]+/restore|move-in)")


@web.middleware
async def auth_guard(request, handler):
    p = request.path
    if not settings.settings().get("hosting", True):
        if via_tunnel(request):
            return web.json_response({"error": "this PC doesn't host sessions"}, status=403)
        if request.method == "POST" and STARTS.fullmatch(p):
            return web.json_response(
                {"error": "this PC doesn't host sessions: enable hosting in Settings to start sessions here"},
                status=409)
    norm_static = posixpath.normpath(p).lower() if p.startswith("/static/") else ""
    is_apk = norm_static == "/static/deck.apk" or p.lower().rstrip("/").endswith("/deck.apk")
    if p in OPEN or (p.startswith("/static/") and not is_apk) \
            or auth.is_host(request.headers.get("Authorization")) \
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


WRITES = re.compile(
    r"/api/(buttons|settings|shelf(-arrange)?|board|devices|pair/(start|claim|decide)|plugins/[^/]+/toggle)(/|$)"
)
SESSION_WRITES = re.compile(r"/api/(sessions|run|agent|bug|build|shell|session-trash|move-in)(/|$)")


@web.middleware
async def site_forward(request, handler):
    if request.method in ("POST", "PUT", "DELETE") and SESSION_WRITES.match(request.path):
        try:
            return await site_forward_(request, handler)
        finally:
            from . import sessions as sessions_api
            sessions_api.poke(request.app)
    return await site_forward_(request, handler)


def _no_writer() -> web.Response:
    return web.json_response({"error": "Deck's main copy is not reachable from this host right now; retry in a few seconds",
                              "retry": True}, status=503)


def _approver(request) -> str:
    return request.get("device", {}).get("id") or ("host" if is_local(request) else "open")


async def forward_to_writer(request, data: bytes | None, extra_headers: dict | None = None) -> web.Response:
    w = site.writer()
    if not w or w.get("current"):
        return _no_writer()
    import aiohttp
    headers = {"Authorization": f"Bearer {auth.host_key()}", "X-Deck-Device": await asender(request),
               "X-Deck-Client-Host": request.host,
               "X-Forwarded-Proto": request.headers.get("X-Forwarded-Proto") or request.scheme,
               **(extra_headers or {})}
    if request.content_type and request.can_read_body:
        headers["Content-Type"] = request.headers["Content-Type"]
    try:
        async with request.app["peer_http"].request(request.method, f"{w['url'].rstrip('/')}{request.path_qs}",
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


async def site_forward_(request, handler):
    if request.method in ("POST", "PUT", "DELETE") and WRITES.match(request.path) and site.role() != "writer" \
            and not from_internal_host(request):
        data = await request.read() or None
        extra: dict[str, str] = {}
        if request.path == "/api/settings" and request.method == "PUT":
            try:
                body = json.loads(data or b"{}")
            except ValueError as e:
                return bad_request(e)
            if not isinstance(body, dict):
                return bad_request("JSON object required")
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
            data = json.dumps(shared_part).encode("utf-8")
        elif request.path in ("/api/pair/start", "/api/pair/decide"):
            extra["X-Deck-Approver"] = _approver(request)
            if request.path == "/api/pair/start":
                resp = await forward_to_writer(request, data, extra)
                if resp.status == 200 and resp.body:
                    try:
                        payload = json.loads(resp.body)
                        if isinstance(payload, dict):
                            return web.json_response(payload | _local_pair_meta())
                    except ValueError:
                        pass
                return resp
        elif request.path == "/api/shelf/link":
            try:
                body = json.loads(data or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("JSON object required")
                body["info"] = await asyncio.to_thread(shelf.link_info, body)
                data = json.dumps(body).encode("utf-8")
            except ValueError as e:
                return bad_request(e)
        elif request.path == "/api/shelf/pin":
            try:
                body = json.loads(data or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("JSON object required")
                name = str(body.get("session", ""))
                if body.get("main") and body.get("folder") and await asyncio.to_thread(sessions.session_exists, name):
                    await asyncio.to_thread(sessions.set_session_project, name, folder=str(body["folder"]))
                if name and "meta" not in body:
                    meta = await asyncio.to_thread(sessions.session_meta, name)
                    if meta:
                        body["meta"] = meta
                data = json.dumps(body).encode("utf-8")
            except ValueError as e:
                return bad_request(e)
        elif (m := re.fullmatch(r"/api/shelf/([^/]+)/text", request.path)) and request.method == "PUT":
            try:
                body = json.loads(data or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("JSON object required")
                patch = await asyncio.to_thread(shelf.edit_local_linked, m[1], str(body.get("text", "")))
                if patch:
                    body["file_patch"] = patch
                    data = json.dumps(body).encode("utf-8")
            except ValueError as e:
                return bad_request(e)
        return await forward_to_writer(request, data, extra)
    return await handler(request)


COMPRESS = re.compile(r"text/|application/(json|javascript)|image/svg")


@web.middleware
async def revalidate(request, handler):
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
    cond_file = isinstance(resp, web.FileResponse) and (
        "If-None-Match" in request.headers or "If-Modified-Since" in request.headers
    )
    if not resp.prepared and resp.status == 200 and not cond_file and COMPRESS.match(ctype or "") \
            and "gzip" in request.headers.get("Accept-Encoding", "") and "Range" not in request.headers:
        resp.enable_compression(web.ContentCoding.gzip)
    return resp


async def get_me(request):
    dev = await asyncio.to_thread(auth.device_for, request.cookies.get(auth.COOKIE), False)
    local = is_local(request)
    return web.json_response({"enforced": (auth.enforced() or via_tunnel(request)) and not local, "local": local,
                              "device": dev and {k: dev[k] for k in ("id", "name")},
                              "pending": bool(dev and dev.get("pending"))})


def _local_pair_meta() -> dict:
    try:
        iroh = config.IROH_ID.read_text(encoding="utf-8").strip()
    except OSError:
        iroh = None
    url = next((h["url"] for h in settings.hosts()["hosts"] if h["current"]), None)
    return {"iroh": iroh, "name": config.HOST_NAME, "url": url}


async def pair_start(request):
    by = request.headers.get("X-Deck-Approver") if from_internal_host(request) else ""
    code = await asyncio.to_thread(auth.new_code, by or _approver(request))
    return web.json_response(code | _local_pair_meta())


async def pair_claim(request):
    body = await read_json_obj(request)
    try:
        token = await asyncio.to_thread(auth.claim, str(body.get("code", "")), str(body.get("name", "")))
    except ValueError as e:
        return bad_request(e)
    resp = web.json_response({"ok": True})
    if from_internal_host(request) and request.headers.get("X-Deck-Client-Host"):
        chost = request.headers["X-Deck-Client-Host"].split(":")[0]
        proto = request.headers.get("X-Forwarded-Proto", "").lower()
        secure = proto == "https" or chost not in ("127.0.0.1", "localhost")
    else:
        local = request.host.split(":")[0] in ("127.0.0.1", "localhost")
        secure = not local or request.headers.get("X-Forwarded-Proto", "").lower() == "https"
    resp.set_cookie(auth.COOKIE, token, max_age=10 * 365 * 86400, httponly=True, secure=secure, samesite="Strict")
    return resp


async def pair_pending(request):
    return web.json_response({"device": await asyncio.to_thread(auth.pending, request.query.get("code", ""))})


async def pair_decide(request):
    body = await read_json_obj(request)
    by = request.headers.get("X-Deck-Approver") if from_internal_host(request) else ""
    try:
        await asyncio.to_thread(auth.decide, str(body.get("code", "")), by or _approver(request), bool(body.get("allow")))
    except ValueError as e:
        return bad_request(e)
    return web.json_response({"ok": True})


def _make_qr_svg(url: str) -> bytes:
    import io

    import qrcode
    import qrcode.image.svg
    img = qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage, border=2)
    buf = io.BytesIO()
    img.save(buf)
    return buf.getvalue()


async def pair_qr(request):
    svg = await asyncio.to_thread(_make_qr_svg, request.query.get("url", ""))
    return web.Response(body=svg, content_type="image/svg+xml")


async def get_devices(request):
    me = request.get("device", {}).get("id")
    return web.json_response([d | {"me": d["id"] == me} for d in await asyncio.to_thread(auth.devices)])


async def del_device(request):
    await asyncio.to_thread(auth.remove, request.match_info["id"])
    return web.json_response({"ok": True})


def routes() -> list:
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
