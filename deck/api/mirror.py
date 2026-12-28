"""Mirrors of this host's local web sites over the iroh tunnel and local self-mirror port.

Sites come from `~/.config/deck/sites.json`, ephemeral local registrations (`POST /api/mirror/sites`), and
optionally `tailscale serve status --json` while migrating off Tailscale.
`/mirror` lists them. `/mirror/<port>/<path>` signs the browser in to `http://s<port>.localhost:<port>`,
a separate origin, so a mirrored page never sees Deck's cookie or API.
"""
import asyncio
import ctypes
import html
import ipaddress
import json
import mimetypes
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote, unquote, urlencode, urlsplit

import aiohttp
from aiohttp import web
from aiohttp.typedefs import Handler
from multidict import CIMultiDict
from yarl import URL

from ..core import auth, config, settings
from . import bad_request, host_only, identity, read_json_obj, site_index, ws_close_timeout, ws_pipe

COOKIE = "deck_mirror"
ENTER = "/.deck-mirror"
LOCAL_SELF = "__local_self__"
PEER_HOST = "__peer_host__"
PEER_BOOTSTRAP = "__peer_bootstrap__"
_PEER_LOGIN_TTL = 3600.0
_BOOTSTRAP_LOGIN_TTL = 300.0
_QUERY_SAFE = "=&:@!$'()*+,;-._~%/?"
_HOST = re.compile(r"s(\d{1,5})\.localhost(?::(\d{1,5}))?")
_HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer", "transfer-encoding",
        "upgrade", "host", "content-length", "content-encoding", "accept-encoding"}
_SITES_TTL = 2.0
_TICKET_TTL = 60.0
_MAX_KEPT = 256
_REWRITE = ("text/html", "text/css", "text/javascript", "application/javascript", "application/json")
_MAX_REWRITE = 8 * 1024 * 1024
_sites: tuple[float, dict[int, dict[str, Any]]] = (0.0, {})
_self_mirror_port: int = 0
_plugin_sites: dict[int, dict[str, Any]] = {}
_ephemeral: dict[int, dict[str, Any]] = {}
_tickets: dict[str, tuple[float, str, int]] = {}
_logins: dict[str, tuple[str, int]] = {}
_peer_login_exp: dict[str, float] = {}
_ts_fail_until: float = 0.0


def set_self_mirror_port(port: int) -> None:
    global _self_mirror_port
    _self_mirror_port = port
    _invalidate_sites()


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        from ctypes import wintypes  # noqa: PLC0415

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k32.GetExitCodeProcess.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        h = k32.OpenProcess(0x1000, False, pid)
        if not h:
            return False
        try:
            code = wintypes.DWORD(0)
            return bool(k32.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259
        finally:
            k32.CloseHandle(h)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _is_loopback_proxy(url: str) -> str | None:
    try:
        p = urlsplit(url.strip())
    except ValueError:
        return None
    if p.scheme not in ("http", "https") or p.username or p.password or p.query or p.fragment:
        return None
    host = (p.hostname or "").lower()
    if host == "localhost":
        pass
    else:
        try:
            if not ipaddress.ip_address(host).is_loopback:
                return None
        except ValueError:
            return None
    if p.port is None or not 1 <= p.port <= 65535:
        return None
    return url.strip().rstrip("/")


def _normalize_mount(raw: str) -> str:
    m = "/" + raw.strip().lstrip("/")
    return m if not re.search(r"[\\\x00-\x1f]", m) else "/"


def _parse_mount_entry(mv: Any) -> str | dict[str, str] | None:
    if isinstance(mv, str):
        return _is_loopback_proxy(mv)
    if isinstance(mv, dict):
        md = cast(dict[str, Any], mv)
        if isinstance(md.get("proxy"), str) and (p := _is_loopback_proxy(md["proxy"])):
            return p
        if isinstance(md.get("dir"), str) and Path(md["dir"]).is_absolute():
            return {"dir": str(Path(md["dir"]))}
    return None


def _parse_mounts(spec: dict[str, Any]) -> dict[str, Any]:
    mounts: dict[str, Any] = {}
    if isinstance(spec.get("mounts"), dict):
        for mk, mv in cast(dict[str, Any], spec["mounts"]).items():
            if (entry := _parse_mount_entry(mv)) is not None:
                mounts[_normalize_mount(str(mk))] = entry
        return mounts
    mount = _normalize_mount(str(spec.get("mount") or "/"))
    if isinstance(spec.get("proxy"), str) and (p := _is_loopback_proxy(spec["proxy"])):
        mounts[mount] = p
    elif isinstance(spec.get("path"), str) and Path(spec["path"]).is_absolute():
        mounts[mount] = {"dir": str(Path(spec["path"]))}
    return mounts


def _normalize_site_spec(port: int, raw: Any, *, self_mirror_port: int | None = None) -> dict[str, Any] | None:
    own = {config.PORT, config.TUNNEL_PORT, _self_mirror_port if self_mirror_port is None else self_mirror_port}
    if not isinstance(raw, dict) or not 1 <= port <= 65535 or port in own:
        return None
    spec = cast(dict[str, Any], raw)
    mounts = _parse_mounts(spec)
    if not mounts or any(isinstance(mv, str) and urlsplit(mv).port in own for mv in mounts.values()):
        return None
    return {
        "host": str(spec.get("host") or config.HOST_NAME),
        "name": str(spec.get("name") or ""),
        "mounts": mounts,
    }


def parse_serve(status: dict[str, Any]) -> dict[int, dict[str, Any]]:
    """Port -> {host, mounts} for every served web site except Deck itself."""
    out: dict[int, dict[str, Any]] = {}
    own = {config.PORT, config.TUNNEL_PORT}
    foreground = cast(dict[str, dict[str, Any]], status.get("Foreground") or {})
    for block in [status, *foreground.values()]:
        for hostport, web_conf in cast(dict[str, dict[str, Any]], block.get("Web") or {}).items():
            name, _, port = str(hostport).rpartition(":")
            mounts: dict[str, Any] = {}
            for mount, handler in cast(dict[str, dict[str, Any]], web_conf.get("Handlers") or {}).items():
                if proxy := handler.get("Proxy"):
                    mounts[mount] = str(proxy).rstrip("/")
                elif handler.get("Path"):
                    mounts[mount] = f"https://{hostport}{mount}".rstrip("/")
            if port.isdigit() and mounts and not any(
                isinstance(t, str) and urlsplit(t).port in own for t in mounts.values()
            ):
                out[int(port)] = {"host": name, "mounts": mounts}
    return out


def _read_tailscale_sites() -> dict[int, dict[str, Any]]:
    global _ts_fail_until
    if os.environ.get("DECK_MIRROR_TAILSCALE", "").strip() == "0" or time.monotonic() < _ts_fail_until:
        return {}
    ts = shutil.which("tailscale") or (r"C:\Program Files\Tailscale\tailscale.exe" if config.WINDOWS else "")
    if not ts or not os.path.isfile(ts):
        return {}
    try:
        r = subprocess.run([ts, "serve", "status", "--json"], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=5, **config.OWN_CONSOLE)
        if r.returncode == 0:
            return parse_serve(cast(dict[str, Any], json.loads(r.stdout or "{}")))
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    _ts_fail_until = time.monotonic() + 60.0
    return {}


def ensure_plugin_site(url: str, name: str = "") -> int | None:
    """Register a loopback plugin web app URL so it is reachable through the mirror."""
    try:
        p = urlsplit(url.strip())
    except ValueError:
        return None
    if p.scheme not in ("http", "https") or not p.port:
        return None
    host = (p.hostname or "").lower()
    if host not in ("127.0.0.1", "localhost", "::1"):
        return None
    if p.port in {config.PORT, config.TUNNEL_PORT, _self_mirror_port}:
        return None
    _plugin_sites[p.port] = {
        "host": config.HOST_NAME,
        "name": name or f"Plugin :{p.port}",
        "mounts": {"/": f"{p.scheme}://127.0.0.1:{p.port}"},
    }
    _invalidate_sites()
    return p.port


def _read_sites_file() -> dict[int, dict[str, Any]]:
    path = config.SITES_FILE
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    out: dict[int, dict[str, Any]] = {}
    for pk, spec in cast(dict[str, Any], raw).items():
        if str(pk).isdigit():
            port = int(pk)
            if norm := _normalize_site_spec(port, spec, self_mirror_port=_self_mirror_port):
                out[port] = norm
    return out


def _prune_ephemeral() -> None:
    for port in [p for p, e in _ephemeral.items() if (pid := e.get("pid")) and not _pid_alive(int(pid))]:
        _ephemeral.pop(port, None)


def _read_sites() -> dict[int, dict[str, Any]]:
    _prune_ephemeral()
    merged = dict(_plugin_sites)
    merged.update(_read_tailscale_sites())
    merged.update(_read_sites_file())
    for port, entry in _ephemeral.items():
        merged[port] = {k: v for k, v in entry.items() if k != "pid"}
    return merged


def _invalidate_sites() -> None:
    global _sites
    _sites = (0.0, {})


async def sites() -> dict[int, dict[str, Any]]:
    global _sites
    if time.monotonic() - _sites[0] > _SITES_TTL or not _sites[0]:
        _sites = (time.monotonic(), await asyncio.to_thread(_read_sites))
    return _sites[1]


def target(site: dict[str, Any], path: str) -> str | dict[str, str] | None:
    """Upstream URL or static directory spec for a raw path: longest matching mount wins."""
    for mount, base in sorted(cast(dict[str, Any], site["mounts"]).items(), key=lambda m: -len(m[0])):
        stem = mount.rstrip("/")
        if path == stem or path.startswith(stem + "/"):
            if isinstance(base, dict):
                base_d = cast(dict[str, Any], base)
                return {"dir": str(base_d["dir"]), "mount": stem or "/", "sub": path[len(stem):]}
            return str(base) + (path[len(stem):] or "/")
    return None


async def address(request: web.Request, url: str) -> dict[str, str] | None:
    """The mirror of a served site's URL for a browser on the tunnel, and the origin that mirror has."""
    u = URL(url)
    served = await sites()
    where = request.host.rpartition(":")[2]
    site = served.get(u.port or 0)
    if site and site["host"] == u.host:
        return {"url": f"/mirror/{u.port}{u.raw_path_qs}", "origin": f"http://s{u.port}.localhost:{where}"}
    u_host = (u.host or "").lower()
    if u_host in ("127.0.0.1", "localhost", "::1") and u.port:
        for port, s in served.items():
            for base in cast(dict[str, Any], s["mounts"]).values():
                if isinstance(base, str) and urlsplit(base).port == u.port:
                    return {"url": f"/mirror/{port}{u.raw_path_qs}", "origin": f"http://s{port}.localhost:{where}"}
    return None


def _safe_path(raw: str) -> str:
    path = "/" + raw.lstrip("/\\")
    if re.search(r"[\\\x00-\x1f]", path):
        return "/"
    return quote(path, safe="/:@!$&'()*+,;=-._~%")


def _safe_location(raw: str) -> str:
    path_part, _, query_part = raw.partition("?")
    out = _safe_path(path_part)
    return f"{out}?{quote(query_part, safe=_QUERY_SAFE)}" if query_part else out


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


async def _directory_rows(app: web.Application) -> list[dict[str, Any]]:
    found = await sites()
    return list(await asyncio.gather(*(
        site_index.describe(app["peer_http"], port, spec.get("name", ""), mount, target(spec, mount))
        for port, spec in found.items() for mount in spec["mounts"]
    )))


def _self_frame_ancestors() -> str:
    return f"'self' http://127.0.0.1:{config.PORT} http://localhost:{config.PORT}"


def _apply_self_csp(headers: CIMultiDict[str]) -> None:
    want = f"frame-ancestors {_self_frame_ancestors()}"
    existing = headers.get("Content-Security-Policy")
    if not existing:
        headers["Content-Security-Policy"] = want
        return
    if "frame-ancestors" in existing.lower():
        headers["Content-Security-Policy"] = re.sub(
            r"frame-ancestors\s+[^;]*", want, existing, flags=re.I
        )
    else:
        headers["Content-Security-Policy"] = f"{existing.rstrip('; ')}; {want}"


async def list_page(request: web.Request) -> web.Response:
    return await site_index.render(request.app, _directory_rows, local=not identity.via_tunnel(request)
                                   and (identity.is_local(request) or identity.is_self_mirror(request)))


async def shortcut(request: web.Request) -> web.Response:
    if request.host.lower() not in ("deck.localhost", "deck.localhost:80") or not identity.is_local(request):
        raise web.HTTPForbidden()
    return await site_index.render(request.app, _directory_rows, local=True)


async def open_site(request: web.Request) -> web.Response:
    port = int(request.match_info["port"])
    if port not in await sites():
        return _page("Not served", f"<p>Nothing is served on port {port} now. <a href='/mirror'>See the list</a>.</p>", 404)
    if identity.via_tunnel(request):
        device = request.cookies.get(auth.COOKIE, "")
        if not device or not request.host.startswith("127.0.0.1:"):
            return _page("Open this over iroh", "<p>Mirror links work on the tunnel address, http://127.0.0.1.</p>", 400)
    elif identity.is_self_mirror(request):
        if not request.host.startswith("127.0.0.1:"):
            return _page("Open this locally", "<p>Local mirror links use http://127.0.0.1.</p>", 400)
        device = LOCAL_SELF
    else:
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
    if device == LOCAL_SELF and not identity.is_self_mirror(request):
        return _page("Forbidden", "<p>Local mirror ticket cannot be used here.</p>", 403)
    if device in (PEER_HOST, PEER_BOOTSTRAP) and not identity.via_tunnel(request):
        return _page("Forbidden", "<p>Peer mirror ticket requires the iroh tunnel.</p>", 403)
    login = secrets.token_urlsafe(32)
    _keep(_logins, login, (device, port))
    if device in (PEER_HOST, PEER_BOOTSTRAP):
        ttl = _BOOTSTRAP_LOGIN_TTL if device == PEER_BOOTSTRAP else _PEER_LOGIN_TTL
        _keep(_peer_login_exp, login, time.monotonic() + ttl)
    resp = web.Response(status=302, headers={"Location": _safe_location(request.query.get("to", "/")),
                                             "Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
    if identity.is_self_mirror(request):
        resp.headers["Content-Security-Policy"] = f"frame-ancestors {_self_frame_ancestors()}"
    if request.headers.get("Sec-Fetch-Dest") == "iframe":
        # Inside Deck's page this site is third-party: a Lax cookie would be dropped. Partitioned keeps it to Deck's page.
        resp.headers["Set-Cookie"] = f"{COOKIE}={login}; HttpOnly; Path=/; Secure; SameSite=None; Partitioned"
    else:
        resp.set_cookie(COOKIE, login, httponly=True, samesite="Lax", path="/")
    return resp


async def _signed_in(request: web.Request, port: int) -> bool:
    tok = request.cookies.get(COOKIE, "")
    device, for_port = _logins.get(tok, ("", 0))
    if for_port != port:
        return False
    if device == LOCAL_SELF:
        return identity.is_self_mirror(request)
    if device in (PEER_HOST, PEER_BOOTSTRAP):
        return identity.via_tunnel(request) and _peer_login_exp.get(tok, 0.0) > time.monotonic()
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


def rewrite_links(text: str, host: str, served: dict[int, dict[str, Any]], where: str, here: int,
                  *, peer_host: bool = False) -> str:
    """Point absolute links to this host's served sites at their mirrors."""
    # PC peer tickets authenticate one site only. Ask the browsing PC's Deck
    # for a fresh ticket when following a link to a different served port.
    base = (f"http://127.0.0.1:{config.PORT}/peer/{quote(config.HOST_NAME, safe='')}"
            if peer_host else f"http://127.0.0.1:{where}")

    def sub(m: re.Match[str]) -> str:
        port = int(m[1] or 443)
        if port == here:
            return f"http://s{port}.localhost:{where}"
        return f"{base}/mirror/{port}" if port in served else m[0]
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


def _down_headers(r: aiohttp.ClientResponse, link: Callable[[str], str], *, self_mirror: bool) -> CIMultiDict[str]:
    out: CIMultiDict[str] = CIMultiDict()
    for k, v in r.headers.items():
        low = k.lower()
        if low == "set-cookie":
            if v.split("=", 1)[0].strip() != COOKIE:
                out.add(k, re.sub(r";\s*(secure|domain=[^;]*)(?=;|$)", "", v, flags=re.I))
        elif low not in _HOP and low != "strict-transport-security":
            out.add(k, link(v) if low in ("location", "content-security-policy", "access-control-allow-origin") else v)
    if self_mirror:
        _apply_self_csp(out)
    return out


def _dir_redirect(request: web.Request, *, self_mirror: bool) -> web.Response:
    qs = f"?{request.rel_url.raw_query_string}" if request.rel_url.raw_query_string else ""
    loc = _safe_location(f"{_safe_path(request.rel_url.raw_path).rstrip('/')}/{qs}")
    headers = CIMultiDict({"Location": loc})
    if self_mirror:
        _apply_self_csp(headers)
    return web.Response(status=302, headers=headers)


def _serve_static_dir(request: web.Request, spec: dict[str, str], *, self_mirror: bool) -> web.StreamResponse:
    if request.method not in ("GET", "HEAD"):
        raise web.HTTPMethodNotAllowed(request.method, ("GET", "HEAD"))
    root = Path(spec["dir"]).resolve()
    raw_sub = unquote(spec["sub"])
    if "\\" in raw_sub or "\x00" in raw_sub:
        raise web.HTTPForbidden()
    rel = raw_sub.lstrip("/")
    if any(part == ".." for part in Path(rel).parts):
        raise web.HTTPForbidden()
    candidate = (root / rel).resolve()
    if not candidate.is_relative_to(root):
        raise web.HTTPForbidden()
    if candidate.is_dir():
        if not request.rel_url.raw_path.endswith("/"):
            return _dir_redirect(request, self_mirror=self_mirror)
        candidate = candidate / "index.html"
    if not candidate.is_file() or not candidate.resolve().is_relative_to(root):
        raise web.HTTPNotFound()
    ctype = mimetypes.guess_type(str(candidate))[0] or "application/octet-stream"
    headers = CIMultiDict({"Cache-Control": "no-cache"})
    if self_mirror:
        _apply_self_csp(headers)
    if request.method == "HEAD":
        return web.Response(status=200, content_type=ctype, headers=headers)
    return web.FileResponse(candidate, headers={**headers, "Content-Type": ctype})


async def _relay_http(
    request: web.Request,
    url: str,
    headers: dict[str, str],
    link: Callable[[str], str],
    *,
    self_mirror: bool,
) -> web.StreamResponse:
    # Keep fixed-length uploads streaming. Encoded bodies may have been
    # decompressed by aiohttp, so their original length is no longer reliable.
    if request.can_read_body and request.content_length is not None and "Content-Encoding" not in request.headers:
        headers["Content-Length"] = str(request.content_length)
    async with request.app["peer_http"].request(
        request.method, URL(url, encoded=True), headers=headers, allow_redirects=False,
        data=request.content if request.can_read_body else None,
        timeout=aiohttp.ClientTimeout(total=None, sock_connect=5, sock_read=300),
    ) as r:
        out = _down_headers(r, link, self_mirror=self_mirror)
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


async def _relay(request: web.Request, port: int, served: dict[int, dict[str, Any]], where: str) -> web.StreamResponse:
    site = served[port]
    tgt = target(site, request.rel_url.raw_path)
    if tgt is None:
        raise web.HTTPNotFound()
    self_mirror = identity.is_self_mirror(request)
    if isinstance(tgt, dict):
        return _serve_static_dir(request, tgt, self_mirror=self_mirror)
    url = f"{tgt}?{request.rel_url.raw_query_string}" if request.rel_url.raw_query_string else tgt
    headers = _up_headers(request, site["host"] if port == 443 else f"{site['host']}:{port}")
    if request.headers.get("Upgrade", "").lower() == "websocket":
        return await _ws(request, url, headers)

    subject, _ = _logins.get(request.cookies.get(COOKIE, ""), ("", 0))

    def link(text: str) -> str:
        return rewrite_links(text, site["host"], served, where, port, peer_host=subject == PEER_HOST)

    try:
        return await _relay_http(request, url, headers, link, self_mirror=self_mirror)
    except (TimeoutError, aiohttp.ClientError, OSError):
        if request.transport is not None and request.transport.is_closing():
            raise
        return _page("Not running", f"<p>{html.escape(site['host'])}:{port} is not answering.</p>", 502)


@web.middleware
async def guard(request: web.Request, handler: Handler) -> web.StreamResponse:
    m = _HOST.fullmatch(request.host)
    if not m:
        return await handler(request)
    if not (identity.via_tunnel(request) or identity.is_self_mirror(request)) or (
        identity.via_tunnel(request) and not settings.flag("hosting", True)
    ):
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


async def api_list_sites(request: web.Request) -> web.Response:
    if not (identity.is_local(request) or identity.from_internal_host(request)):
        raise web.HTTPForbidden(text="local access only")
    if request.query.get("directory") == "1":
        return web.json_response({"entries": await _directory_rows(request.app)})
    self_port = int(request.app.get("self_mirror_port") or _self_mirror_port)
    found = await sites()
    return web.json_response({"self_mirror_port": self_port, "sites": {str(p): s for p, s in sorted(found.items())}})


async def _resolve_ticket_subject(body: dict[str, Any]) -> tuple[str | None, web.Response | None]:
    raw_tok = body.get("device_token")
    dev_tok = raw_tok.strip() if isinstance(raw_tok, str) else ""
    if dev_tok:
        dev = await asyncio.to_thread(auth.device_for, dev_tok)
        if dev and not dev.get("pending"):
            return dev_tok, None
        if dev or await asyncio.to_thread(auth.devices):
            return None, web.json_response({"error": "device not approved"}, status=403)
        return PEER_BOOTSTRAP, None
    if body.get("local_caller") is True:
        return PEER_HOST, None
    return None, web.json_response({"error": "device token required"}, status=403)


async def api_mirror_ticket(request: web.Request) -> web.Response:
    host_only(request)
    body = await read_json_obj(request)
    raw_port = body.get("port")
    if not isinstance(raw_port, int) or isinstance(raw_port, bool):
        return bad_request("port must be an integer")
    if raw_port not in await sites():
        return web.json_response({"error": f"port {raw_port} is not served"}, status=404)
    subject, err = await _resolve_ticket_subject(body)
    if err is not None or subject is None:
        return err or web.json_response({"error": "device not approved"}, status=403)
    to = _safe_location(str(body.get("path") or "/"))
    ticket = secrets.token_urlsafe(32)
    _keep(_tickets, ticket, (time.monotonic() + _TICKET_TTL, subject, raw_port))
    return web.json_response({"enter": f"{ENTER}?{urlencode({'t': ticket, 'to': to})}"})


async def api_register_site(request: web.Request) -> web.Response:
    if not identity.is_local(request):
        raise web.HTTPForbidden(text="local access only")
    body = await read_json_obj(request)
    raw_port = body.get("port")
    if not isinstance(raw_port, int) or isinstance(raw_port, bool):
        return bad_request("port must be an integer")
    self_port = int(request.app.get("self_mirror_port") or _self_mirror_port)
    norm = _normalize_site_spec(raw_port, body, self_mirror_port=self_port)
    if not norm:
        return bad_request("provide a valid port and loopback proxy URL or absolute directory path")
    entry: dict[str, Any] = dict(norm)
    raw_pid = body.get("pid")
    if isinstance(raw_pid, int) and not isinstance(raw_pid, bool) and raw_pid > 0:
        entry["pid"] = raw_pid
    _ephemeral[raw_port] = entry
    _invalidate_sites()
    mount = min(norm["mounts"], key=len)
    url = f"http://127.0.0.1:{self_port}/mirror/{raw_port}{mount}" if self_port else f"/mirror/{raw_port}{mount}"
    return web.json_response({"ok": True, "port": raw_port, "url": url, "self_mirror_port": self_port})


async def api_unregister_site(request: web.Request) -> web.Response:
    if not identity.is_local(request):
        raise web.HTTPForbidden(text="local access only")
    port = int(request.match_info["port"])
    removed = _ephemeral.pop(port, None) is not None
    _invalidate_sites()
    return web.json_response({"ok": True, "removed": removed})


def routes() -> list[web.RouteDef]:
    return [
        web.get("/mirror", list_page),
        web.get("/mirror/", list_page),
        web.get(r"/mirror/{port:\d{1,5}}", open_site),
        web.get(r"/mirror/{port:\d{1,5}}/{tail:.*}", open_site),
        web.get("/api/mirror/sites", api_list_sites),
        web.post("/api/mirror/sites", api_register_site),
        web.delete(r"/api/mirror/sites/{port:\d{1,5}}", api_unregister_site),
        web.post("/api/mirror/ticket", api_mirror_ticket),
    ]
